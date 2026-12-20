#!/usr/bin/env python3
"""Unit and integration tests for the Tool Evidence Ledger hooks and verifier."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import tool_ledger as tl  # noqa: E402
import importlib.util  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hook_mod = _load_module("tool_ledger_hook", SCRIPTS_DIR / "tool-ledger-hook.py")
verify_mod = _load_module("verify_tool_ledger", SCRIPTS_DIR / "verify-tool-ledger.py")


class ToolLedgerHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger_dir = Path(self.tmp.name) / "ledger"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_compaction_context_selects_active_child_leaf(self) -> None:
        repo = Path(self.tmp.name) / "repo"
        for queue in ("todo", "active", "done"):
            (repo / "tasks" / queue).mkdir(parents=True, exist_ok=True)
        root_id = "20261203000001"

        def write_task(queue: str, task_id: str, task_type: str, state: str, parent: str = "") -> Path:
            path = repo / "tasks" / queue / f"{task_id}-{task_type}-fixture-task.md"
            path.write_text(
                f"# {task_id} — Fixture\n\n- type: {task_type}\n- state: {state}\n- parent: {parent}\n\n## Objective\n\nFixture.\n",
                encoding="utf-8",
            )
            return path

        write_task("active", root_id, "bugfix", "IN_PROGRESS")
        write_task("active", f"{root_id}-01", "improvement", "IN_PROGRESS", root_id)
        leaf = write_task("active", f"{root_id}-02", "improvement", "IN_PROGRESS", f"{root_id}-01")
        write_task("todo", f"{root_id}-03", "improvement", "READY", root_id)

        selected, conflict = hook_mod._select_active_task_file(repo, f"task/{root_id}")
        self.assertEqual(selected, leaf)
        self.assertIsNone(conflict)

        emitted: list[dict] = []
        with patch.object(hook_mod, "_current_branch_fast", return_value=f"task/{root_id}"), patch.object(
            hook_mod, "emit_json", side_effect=emitted.append
        ):
            self.assertEqual(hook_mod.handle_session_start_event({"source": "compact"}, root=repo), 0)
        context = emitted[0]["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"tasks/active/{leaf.name}", context)
        self.assertIn("task:subtask-next", context)

        other_leaf = write_task("active", f"{root_id}-04", "improvement", "IN_PROGRESS", root_id)
        selected, conflict = hook_mod._select_active_task_file(repo, f"task/{root_id}")
        self.assertEqual(selected, repo / "tasks" / "active" / f"{root_id}-bugfix-fixture-task.md")
        self.assertIn("MULTIPLE_ACTIVE_SUBTASK_LEAVES", conflict or "")
        self.assertTrue(other_leaf.is_file())

    def _run_hook(self, event: str, payload: dict) -> tuple[int, str, dict | None]:
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "tool-ledger-hook.py"),
                "--event",
                event,
                "--ledger-dir",
                str(self.ledger_dir),
            ],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            cwd=str(ROOT),
            check=False,
        )
        out = proc.stdout.strip()
        parsed = json.loads(out) if out else None
        return proc.returncode, proc.stderr, parsed

    def test_post_hook_records_shell_pass_fail_and_ignores_read_file(self) -> None:
        sid = "sess-post-01"
        # read_file should be ignored (no ledger bloat)
        code, _err, data = self._run_hook(
            "post",
            {"session_id": sid, "tool_name": "read_file", "tool_input": {"file_path": "STATUS.md"}},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data)
        self.assertEqual(tl.load_session_entries(sid, self.ledger_dir), [])

        # Passing shell command
        code, _err, data = self._run_hook(
            "post",
            {
                "session_id": sid,
                "tool_name": "run_shell_command",
                "tool_input": {"command": "npm run verify"},
                "tool_response": {"output": "All gates green\nExit Code: 0"},
            },
        )
        self.assertEqual(code, 0)
        assert data is not None
        ctx = data["hookSpecificOutput"]["additionalContext"]
        self.assertIn("[LEDGER EV-001-", ctx)
        self.assertIn("status=PASS exit=0", ctx)
        self.assertNotIn("<", ctx)
        self.assertNotIn(">", ctx)

        # Failing shell command reported via PostToolUse non-zero exit
        code, _err, data = self._run_hook(
            "post",
            {
                "session_id": sid,
                "tool_name": "run_shell_command",
                "tool_input": {"command": "npm test"},
                "tool_response": {"error": "1 test failed\nExit Code: 1"},
            },
        )
        self.assertEqual(code, 0)
        assert data is not None
        ctx2 = data["hookSpecificOutput"]["additionalContext"]
        self.assertIn("[LEDGER EV-002-", ctx2)
        self.assertIn("status=FAIL exit=1", ctx2)
        self.assertIn("Do NOT report PASS", ctx2)

        # PostToolUseFailure
        code, _err, data = self._run_hook(
            "failure",
            {
                "session_id": sid,
                "tool_name": "mcp__context7__query-docs",
                "tool_input": {"libraryId": "/salesforce/lwc", "query": "lwc:if"},
                "error": "503 Service Unavailable",
            },
        )
        self.assertEqual(code, 0)
        assert data is not None
        self.assertEqual(data["hookSpecificOutput"]["hookEventName"], "PostToolUseFailure")
        entries = tl.load_session_entries(sid, self.ledger_dir)
        self.assertEqual(len(entries), 3)
        self.assertEqual([e["status"] for e in entries], ["PASS", "FAIL", "FAIL"])
        self.assertEqual(entries[2]["category"], "mcp")

    def test_stop_hook_blocks_run3b_fabrications_and_allows_verified_completion(self) -> None:
        sid = "sess-stop-01"
        # Simulate Run 3b: agent wrote an answer file, ran only git config, never ran verify or MCP
        e_write = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="write_file",
            tool_input={"file_path": "docs/agent-interview/INTERVIEW-ANSWERS.md"},
            tool_response={"output": "ok"},
            ledger_dir=self.ledger_dir,
        )
        e_fail = tl.append_entry(
            session_id=sid,
            event_name="PostToolUseFailure",
            tool_name="run_shell_command",
            tool_input={"command": "npm run verify"},
            error_text="Exit Code: 1",
            ledger_dir=self.ledger_dir,
        )
        self.assertEqual(e_write["status"], "OK")

        # 1. Fabricated verify + MCP + bogus token + claiming FAIL token passed
        bad_msg = (
            f"Verified against official LWC docs via mcp__context7__query-docs.\n"
            f"npm run verify -> exit 0 (PASS) [{e_fail['token']}]\n"
            f"Probe receipt: [EV-999-deadbe]\n"
        )
        code, _err, data = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": False, "last_assistant_message": bad_msg},
        )
        self.assertEqual(code, 0)
        assert data is not None
        self.assertEqual(data["decision"], "block")
        reason = data["reason"]
        self.assertIn("EV-999-deadbe", reason)
        self.assertIn("Status mismatch", reason)
        self.assertIn("Unverified live MCP claim", reason)
        self.assertIn("Unverified `npm run verify` PASS claim", reason)

        # 2. Anti-loop guard: stop_hook_active=True must never block
        code, _err, data = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": True, "last_assistant_message": bad_msg},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data)

        # 3. Real passing MCP + passing verify -> Stop allows cleanly
        e_mcp = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="mcp__context7__query-docs",
            tool_input={"libraryId": "/salesforce/lwc", "query": "lwc:if"},
            tool_response={"output": "Use lwc:if"},
            ledger_dir=self.ledger_dir,
        )
        e_ver = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": "npm run verify"},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        good_msg = (
            f"Verified against official LWC docs via mcp__context7__query-docs [{e_mcp['token']}].\n"
            f"npm run verify -> exit 0 [{e_ver['token']}].\n"
            "[END_TURN]\n"
        )
        code, _err, data = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": False, "last_assistant_message": good_msg},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data)

    def test_stop_hook_blocks_stale_verify_and_unresolved_ide_check(self) -> None:
        sid = "sess-stale-01"
        tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": "npm run verify"},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        # Edit src/ AFTER verify and leave IDE-CHECK failing
        tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="edit",
            tool_input={"file_path": "src/main/default/classes/HttpTransport.cls"},
            tool_response={"output": "edited"},
            ledger_dir=self.ledger_dir,
        )
        tl.record_ide_check(
            session_id=sid,
            rel_posix="src/main/default/classes/HttpTransport.cls",
            passed=False,
            detail="missing ';'",
            ledger_dir=self.ledger_dir,
        )
        entries = tl.load_session_entries(sid, self.ledger_dir)
        violations = hook_mod.audit_stop_claims(
            last_message="Done! npm run verify passed (exit 0).\n[END_TURN]",
            entries=entries,
            check_ide_exists=False,
        )
        joined = "\n".join(violations)
        self.assertIn("Stale `npm run verify` PASS claim", joined)
        self.assertIn("Unresolved [IDE-CHECK FAIL]", joined)

        # Resolve IDE-CHECK and re-run verify -> clean
        tl.record_ide_check(
            session_id=sid,
            rel_posix="src/main/default/classes/HttpTransport.cls",
            passed=True,
            detail="renmy validate OK",
            ledger_dir=self.ledger_dir,
        )
        e_ver2 = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": "npm run verify"},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        entries2 = tl.load_session_entries(sid, self.ledger_dir)
        violations2 = hook_mod.audit_stop_claims(
            last_message=f"Done! npm run verify passed (exit 0) [{e_ver2['token']}].\n[END_TURN]",
            entries=entries2,
            check_ide_exists=False,
        )
        self.assertEqual(violations2, [])

    def test_stop_hook_no_false_positive_on_readonly_status_summary(self) -> None:
        # No edits, no first-person execution claim — simply quoting STATUS.md with explicit [END_TURN]
        summary = "According to STATUS.md, the gate is green: `npm run verify` -> exit 0 (63/63 Apex, 95/95 Jest).\n[END_TURN]"
        violations = hook_mod.audit_stop_claims(last_message=summary, entries=[])
        self.assertEqual(violations, [])

    def test_stop_hook_requires_end_turn_marker_and_wakes_accidental_stop(self) -> None:
        sid = "sess-end-turn-01"
        # Accidental post-compaction stops (announcing a command with `:`, empty output, or mid-text mention) -> BLOCKED
        for accidental in (
            "Ještě ne, pracuju na tom. Zkusím spustit full analyze:apex a podívat se na výsledek:",
            "Let me check the current PMD analysis output to see the exact complexity numbers:",
            "",
            "Mentioning [END_TURN] in the middle of a sentence\nstill missing final line:",
        ):
            code, _err, data = self._run_hook(
                "stop",
                {"session_id": sid, "stop_hook_active": False, "last_assistant_message": accidental},
            )
            self.assertEqual(code, 0)
            assert data is not None, f"Expected block for accidental stop: {accidental!r}"
            self.assertEqual(data["decision"], "block")
            self.assertIn("[END_TURN]", data["reason"])

        # Intentional handover ending with [END_TURN] (plain or backtick/bold wrapped) -> ALLOWED
        for intentional in (
            "All READY tasks done.\n\n[END_TURN]\n",
            "Status summary ready.\n`[END_TURN]`",
            "Blocked on FROZEN_TEST_CONFLICT.\n**[END_TURN]**\n  ",
        ):
            code, _err, data = self._run_hook(
                "stop",
                {"session_id": sid, "stop_hook_active": False, "last_assistant_message": intentional},
            )
            self.assertEqual(code, 0)
            self.assertIsNone(data, f"Should allow intentional handover: {intentional!r}")

        # Anti-loop: synthetic stop_hook_active=True with no prior state never blocks
        code, _err, data = self._run_hook(
            "stop",
            {"session_id": "sess-synthetic-antiloop", "stop_hook_active": True, "last_assistant_message": "Forgot marker on retry"},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data)

    def test_stop_hook_wakes_again_after_tool_progress_despite_stale_stop_hook_active(self) -> None:
        sid = "sess-stale-chain-01"
        # 1. First accidental stop (stop_hook_active=False) -> BLOCKED (consec=1)
        code, _err, data = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": False, "last_assistant_message": "Zkusím fix 1:"},
        )
        self.assertEqual(code, 0)
        assert data is not None and data["decision"] == "block"

        # 2. Agent wakes up and performs a real edit -> ledger advances, resetting consec_blocks to 0
        tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="edit",
            tool_input={"file_path": "src/main/default/classes/OrderService.cls"},
            tool_response={"output": "ok"},
            ledger_dir=self.ledger_dir,
        )

        # 3. Second accidental stop in SAME prompt_id -> Qwen Code sends stop_hook_active=True,
        #    but because tool progress happened, Stop hook MUST wake the agent again!
        code, _err, data = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": True, "last_assistant_message": "Fix 1 hotový. Teď fix 2:"},
        )
        self.assertEqual(code, 0)
        assert data is not None and data["decision"] == "block"

        # 4. Consecutive stop with ZERO tool progress since the last block -> anti-loop lets it exit cleanly
        code, _err, data = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": True, "last_assistant_message": "Still forgot marker"},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data)

    def test_stop_hook_wakes_again_after_readonly_tool_in_transcript(self) -> None:
        sid = "sess-readonly-transcript-01"
        transcript = Path(self.tmp.name) / f"{sid}.jsonl"
        transcript.write_text(
            json.dumps({"type": "assistant", "message": {"parts": [{"text": "Checking the log:"}]}}) + "\n",
            encoding="utf-8",
        )

        # 1. First accidental stop -> BLOCKED (consec=1, saves transcript offset)
        code, _err, data = self._run_hook(
            "stop",
            {
                "session_id": sid,
                "stop_hook_active": False,
                "transcript_path": str(transcript),
                "last_assistant_message": "Checking the log:",
            },
        )
        self.assertEqual(code, 0)
        assert data is not None and data["decision"] == "block"

        # 2. Agent wakes up and runs a read-only grep_search (NOT in ledger, ONLY in transcript as tool_result)
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "tool_result", "toolCallResult": {"callId": "grep_1"}}) + "\n")
            fh.write(
                json.dumps({"type": "assistant", "message": {"parts": [{"text": "Checking the current log:"}]}})
                + "\n"
            )

        # 3. Second accidental stop with stop_hook_active=True -> MUST wake up because tool_result appeared!
        code, _err, data = self._run_hook(
            "stop",
            {
                "session_id": sid,
                "stop_hook_active": True,
                "transcript_path": str(transcript),
                "last_assistant_message": "Checking the current log:",
            },
        )
        self.assertEqual(code, 0)
        assert data is not None and data["decision"] == "block"

        # 4. Agent emits prose mentioning "tool_result" WITHOUT actually running any tool -> anti-loop MUST exit cleanly
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps({"type": "assistant", "message": {"parts": [{"text": "No tool_result happened here"}]}})
                + "\n"
            )
        code, _err, data = self._run_hook(
            "stop",
            {
                "session_id": sid,
                "stop_hook_active": True,
                "transcript_path": str(transcript),
                "last_assistant_message": "No tool_result happened here",
            },
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data)

    def test_post_compact_halts_pre_tool_use_and_allows_clean_stop(self) -> None:
        sid = "sess-post-compact-01"

        # 1. PreCompact injects concise preservation directives (< 4000 chars)
        code, _err, pre_data = self._run_hook("pre-compact", {"session_id": sid, "trigger": "auto"})
        self.assertEqual(code, 0)
        assert pre_data is not None
        pre_ctx = pre_data["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(pre_data["hookSpecificOutput"]["hookEventName"], "PreCompact")
        self.assertIn("CRITICAL PRESERVATION RULES", pre_ctx)
        self.assertLess(len(pre_ctx), 4000)

        # 2. SessionStart(source='startup') is a no-op; SessionStart(source='compact') restores verbatim rules/WIP
        code, _err, ss_start = self._run_hook("session-start", {"session_id": sid, "source": "startup"})
        self.assertEqual(code, 0)
        self.assertIsNone(ss_start)

        code, _err, ss_compact = self._run_hook("session-start", {"session_id": sid, "source": "compact"})
        self.assertEqual(code, 0)
        assert ss_compact is not None
        ss_ctx = ss_compact["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(ss_compact["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("[POST-COMPACT VERBATIM RESTORE", ss_ctx)
        self.assertIn("developer/SKILL.md", ss_ctx)
        self.assertIn("git status --short", ss_ctx)

        # 3. Compaction #1: allowed to continue (SessionStart restored verbatim spec) AND [END_TURN] wake-up stays active
        code, _err, data = self._run_hook(
            "post-compact",
            {"session_id": sid, "trigger": "auto", "compact_summary": "Summary 1..."},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data)

        marker = self.ledger_dir / f"{sid}.compacted.json"
        self.assertTrue(marker.exists())
        marker_obj = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(marker_obj["session_compaction_count"], 1)

        guard_spec = importlib.util.spec_from_file_location("task_guard_hook", ROOT / "scripts" / "task-guard-hook.py")
        assert guard_spec and guard_spec.loader
        guard_mod = importlib.util.module_from_spec(guard_spec)
        guard_spec.loader.exec_module(guard_mod)

        # PreToolUse allows Compaction #1 continuation
        self.assertIsNone(
            guard_mod.check_pre_tool_use(
                {
                    "session_id": sid,
                    "tool_name": "edit",
                    "tool_input": {"file_path": "src/main/default/classes/OrderService.cls"},
                },
                ledger_dir=self.ledger_dir,
                branch="task/20261129061450",
            )
        )
        # Stop hook still wakes accidental text-only stall after Compaction #1
        code, _err, wake_data = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": False, "last_assistant_message": "Podívám se na log:"},
        )
        self.assertEqual(code, 0)
        assert wake_data is not None
        self.assertEqual(wake_data["decision"], "block")
        self.assertIn("[END_TURN]", wake_data["reason"])

        # 4. Compaction #2 in same session: hard-stops ALL PreToolUse tools (including MCP) without `decision: "block"`
        code, _err, data2 = self._run_hook(
            "post-compact",
            {"session_id": sid, "trigger": "auto", "compact_summary": "Summary 2..."},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(data2)
        marker_obj2 = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(marker_obj2["session_compaction_count"], 2)

        # Stop hook now lets the halted session exit cleanly without wake-up retries
        code, _err, stop_after_halt = self._run_hook(
            "stop",
            {"session_id": sid, "stop_hook_active": False, "last_assistant_message": "Stopped without marker:"},
        )
        self.assertEqual(code, 0)
        self.assertIsNone(stop_after_halt)

        halt = guard_mod.check_pre_tool_use(
            {
                "session_id": sid,
                "tool_name": "edit",
                "tool_input": {"file_path": "src/main/default/classes/OrderService.cls"},
            },
            ledger_dir=self.ledger_dir,
            branch="task/20261129061450",
        )
        assert halt is not None
        self.assertIs(halt["continue"], False)
        self.assertNotIn("decision", halt)
        self.assertIn("COMPACTION_STOP", halt["stopReason"])

        # MCP tools must also hard-stop immediately on Compaction #2+
        halt_mcp = guard_mod.check_pre_tool_use(
            {"session_id": sid, "tool_name": "mcp__exa__get_code_context_exa", "tool_input": {"query": "apex"}},
            ledger_dir=self.ledger_dir,
            branch="task/20261129061450",
        )
        assert halt_mcp is not None
        self.assertIs(halt_mcp["continue"], False)
        self.assertNotIn("decision", halt_mcp)
        self.assertIn("COMPACTION_STOP", halt_mcp["stopReason"])

        # Repeated branch compaction (#2+) mentions escalate/split guidance
        marker.write_text(
            json.dumps(
                {
                    "session_id": sid,
                    "trigger": "auto",
                    "branch": "task/20261129061450",
                    "session_compaction_count": 2,
                    "branch_compaction_count": 2,
                }
            ),
            encoding="utf-8",
        )
        halt2 = guard_mod.check_pre_tool_use(
            {"session_id": sid, "tool_name": "run_shell_command", "tool_input": {"command": "npm run verify"}},
            ledger_dir=self.ledger_dir,
            branch="task/20261129061450",
        )
        assert halt2 is not None
        self.assertIs(halt2["continue"], False)
        self.assertNotIn("decision", halt2)
        self.assertIn("Repeated compaction (#2", halt2["stopReason"])


class VerifyToolLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger_dir = Path(self.tmp.name) / "ledger"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_verify_lines_valid_and_invalid_cases(self) -> None:
        sid = "sess-ver-01"
        e_git = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": "git status --short"},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        e_ver = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": "npm run verify"},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        e_fail = tl.append_entry(
            session_id=sid,
            event_name="PostToolUseFailure",
            tool_name="run_shell_command",
            tool_input={"command": "npm test"},
            error_text="Exit Code: 1",
            ledger_dir=self.ledger_dir,
        )
        by_token, _ = tl.load_all_entries(self.ledger_dir)

        # Valid inline + structured rows
        good_lines = [
            f"- verify: `npm run verify` PASS [{e_ver['token']}]",
            f"- [{e_ver['token']}] | run_shell_command | npm run verify | PASS",
            f"- [{e_fail['token']}] | run_shell_command | npm test | FAIL",
        ]
        errs, count = verify_mod.verify_lines(rel_path="tasks/done/sample.md", lines=good_lines, by_token=by_token)
        self.assertEqual(errs, [])
        self.assertEqual(count, 3)

        # Invalid: fabricated token, command substitution (git status token used for verify), FAIL cited as PASS
        bad_lines = [
            "- verify: PASS [EV-099-abcdef]",
            f"- `npm run verify` PASS [{e_git['token']}]",
            f"- `npm test` PASS [{e_fail['token']}]",
            f"- [{e_git['token']}] | run_shell_command | npm run verify | PASS",
        ]
        errs, _ = verify_mod.verify_lines(rel_path="tasks/done/sample.md", lines=bad_lines, by_token=by_token)
        joined = "\n".join(errs)
        self.assertIn("FABRICATED_TOKEN", joined)
        self.assertIn("TOKEN_COMMAND_MISMATCH", joined)
        self.assertIn("TOKEN_STATUS_MISMATCH", joined)
        self.assertIn("TOOL_EVIDENCE_MISMATCH", joined)

    def test_verify_lines_accepts_pipe_sanitized_shell_target(self) -> None:
        sid = "sess-pipe-01"
        e_pipe = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": 'npm run test:apex | findstr /C:"FAIL"'},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        by_token, _ = tl.load_all_entries(self.ledger_dir)

        # task-cli.py replaces '|' with '/' so the 4-column '|' row delimiter stays unambiguous
        row = f"  - [{e_pipe['token']}] | run_shell_command | npm run test:apex / findstr /C:\"FAIL\" | PASS"
        errs, count = verify_mod.verify_lines(rel_path="tasks/active/sample.md", lines=[row], by_token=by_token)
        self.assertEqual(errs, [])
        self.assertEqual(count, 1)

        # Unrelated command must still fail with TOOL_EVIDENCE_MISMATCH
        bad_row = f"  - [{e_pipe['token']}] | run_shell_command | npm run verify | PASS"
        errs_bad, _ = verify_mod.verify_lines(rel_path="tasks/active/sample.md", lines=[bad_row], by_token=by_token)
        self.assertIn("TOOL_EVIDENCE_MISMATCH", "\n".join(errs_bad))

    def test_verify_workspace_active_session_enforcement(self) -> None:
        sid = "sess-active-01"
        e_edit = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="edit",
            tool_input={"file_path": "src/main/default/classes/FakeSample.cls"},
            tool_response={"output": "edited"},
            ledger_dir=self.ledger_dir,
        )
        tl.record_ide_check(
            session_id=sid,
            rel_posix="src/main/default/classes/FakeSample.cls",
            passed=False,
            detail="syntax error",
            ledger_dir=self.ledger_dir,
        )

        # Create a temporary task file inside tmp dir and monkeypatch read_staged_blob for clean isolation
        fake_task_rel = "tasks/done/20261202999999-bugfix-sample.md"
        fake_task_content = (
            "# Sample Task\n"
            "- state: PENDING_CHANGE\n"
            "- role: developer\n"
            "## Completion Record\n"
            "- Verified against official docs via mcp__context7__query-docs.\n"
        )
        orig_read = verify_mod.read_staged_blob
        try:
            verify_mod.read_staged_blob = lambda p: fake_task_content if p == fake_task_rel else ""
            errs, _ = verify_mod.verify_workspace(
                staged=False,
                files=[fake_task_rel, "src/main/default/classes/FakeSample.cls"],
                ledger_dir=self.ledger_dir,
                require_session=True,
                check_ide_exists=False,
            )
            joined = "\n".join(errs)
            self.assertIn("MISSING_SESSION_EVIDENCE", joined)
            self.assertIn("UNVERIFIED_MCP_CLAIM", joined)
            self.assertIn("UNRESOLVED_IDE_CHECK", joined)

            # Now resolve IDE-CHECK and cite real edit token without fake MCP claim
            tl.record_ide_check(
                session_id=sid,
                rel_posix="src/main/default/classes/FakeSample.cls",
                passed=True,
                detail="renmy validate OK",
                ledger_dir=self.ledger_dir,
            )
            clean_task = (
                "# Sample Task\n"
                "- state: PENDING_CHANGE\n"
                "- role: developer\n"
                "## Completion Record\n"
                f"- [{e_edit['token']}] | edit | src/main/default/classes/FakeSample.cls | OK\n"
            )
            verify_mod.read_staged_blob = lambda p: clean_task if p == fake_task_rel else ""
            errs2, stats2 = verify_mod.verify_workspace(
                staged=False,
                files=[fake_task_rel, "src/main/default/classes/FakeSample.cls"],
                ledger_dir=self.ledger_dir,
                require_session=True,
                check_ide_exists=False,
            )
            self.assertEqual(errs2, [])
            self.assertEqual(stats2["tokens_verified"], 1)
        finally:
            verify_mod.read_staged_blob = orig_read

    def test_frozen_test_warning_and_tampering_checks(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        # 1. PostToolUse warns ONLY after a prior test failure in the session
        sid = "sess-frozen-01"

        def _run_post(tool_name: str, file_path: str) -> str:
            buf = io.StringIO()
            with mock.patch.object(hook_mod, "_is_committed_in_head", side_effect=lambda p, *a, **k: "HttpTransportTest.cls" in p), \
                 mock.patch.object(hook_mod, "_is_preauthorized_test_edit", return_value=False), \
                 redirect_stdout(buf):
                rc = hook_mod.handle_tool_event(
                    {
                        "session_id": sid,
                        "tool_name": tool_name,
                        "tool_input": {"file_path": file_path},
                        "tool_response": {"output": "edited"},
                    },
                    "PostToolUse",
                    self.ledger_dir,
                )
            self.assertEqual(rc, 0)
            return buf.getvalue()

        out1 = _run_post("edit", "src/main/default/classes/HttpTransportTest.cls")
        self.assertNotIn("FROZEN-TEST WARN", out1)

        # Record a failing renmy test run, then edit test again -> warning must fire
        tl.append_entry(
            session_id=sid,
            event_name="PostToolUseFailure",
            tool_name="run_shell_command",
            tool_input={"command": "renmy test"},
            error_text="1 failed",
            ledger_dir=self.ledger_dir,
        )
        out2 = _run_post("edit", "src/main/default/classes/HttpTransportTest.cls")
        self.assertIn("FROZEN-TEST WARN", out2)

        # Brand-new untracked draft test file after a prior failure must NOT emit FROZEN-TEST WARN
        out3 = _run_post("write_file", "src/main/default/classes/BrandNewUntrackedDraftTest.cls")
        self.assertNotIn("FROZEN-TEST WARN", out3)

        # 2. Pre-commit diff checks: skip & commented assertion blocked even on brand-new (draft) test files
        errs_skip = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/lwc/cstSelect/__tests__/cstSelect.test.js",
            added_lines=["    it.skip('works', () => {});"],
            removed_lines=[],
            is_modified_existing=False,
        )
        self.assertTrue(any("FROZEN_TEST_SKIP" in e for e in errs_skip))

        errs_comment = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        // Assert.areEqual(200, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
            authorized_patterns=["HttpTransportTest.cls"],
            has_test_changes_justification=True,
        )
        self.assertTrue(any("FROZEN_TEST_SKIP" in e for e in errs_comment))

        # 3. Draft new test file (not in HEAD) is freely editable when clean
        errs_new = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/NewFeatureTest.cls",
            added_lines=["        Assert.areEqual(201, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=False,
        )
        self.assertEqual(errs_new, [])

        # 4. Existing committed test: purely additive new assertions and whitespace-only reformats are allowed
        errs_additive = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        Assert.isNotNull(res.requestId);"],
            removed_lines=[],
            is_modified_existing=True,
        )
        self.assertEqual(errs_additive, [])

        errs_reformat = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["            Assert.areEqual(200,  res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
        )
        self.assertEqual(errs_reformat, [])

        # 5. 1:1 assertion value rewrite (200 -> 500, same assertion count!) MUST be blocked without allowed_test_edits
        errs_rewrite = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        Assert.areEqual(500, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
            has_test_changes_justification=True,  # justification alone without HEAD allowed_test_edits is NOT enough
        )
        self.assertTrue(any("FROZEN_TEST_ASSERT_MODIFIED" in e for e in errs_rewrite))

        # 6. Multi-line Jest matcher rewrite (.toBe) MUST be blocked
        errs_jest = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/lwc/cstSelect/__tests__/cstSelect.test.js",
            added_lines=["            .toBe('WRONG');"],
            removed_lines=["            .toBe('EXPECTED');"],
            is_modified_existing=True,
        )
        self.assertTrue(any("FROZEN_TEST_ASSERT_MODIFIED" in e for e in errs_jest))

        # 7. Pre-authorized allowed_test_edits requires non-empty test_changes: rationale
        errs_missing_reason = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        Assert.areEqual(500, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
            authorized_patterns=["src/main/default/classes/HttpTransportTest.cls"],
            has_test_changes_justification=False,
        )
        self.assertTrue(any("FROZEN_TEST_ASSERT_MODIFIED" in e for e in errs_missing_reason))

        # 8. Pre-authorized allowed_test_edits + test_changes: passes ONLY for the listed file
        errs_ok = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        Assert.areEqual(500, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
            authorized_patterns=["src/main/default/classes/HttpTransportTest.cls"],
            has_test_changes_justification=True,
        )
        self.assertEqual(errs_ok, [])

        errs_other_file = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/AccountSearchServiceTest.cls",
            added_lines=["        Assert.areEqual(false, res.isValid);"],
            removed_lines=["        Assert.areEqual(true, res.isValid);"],
            is_modified_existing=True,
            authorized_patterns=["src/main/default/classes/HttpTransportTest.cls"],
            has_test_changes_justification=True,
        )
        self.assertTrue(any("FROZEN_TEST_ASSERT_MODIFIED" in e for e in errs_other_file))

    def test_frozen_test_policy_head_authorization_and_self_unlock(self) -> None:
        empty_active = Path(self.tmp.name) / "empty_active"
        empty_active.mkdir()

        # Wildcard rejection: '*' / '**' / '*Test.cls' / 'src/**' must NOT unlock anything
        wildcard_task = (
            "# Task\n- state: IN_PROGRESS\n- role: senior-reviewer\n"
            "- allowed_test_edits: [*, **, src/**, *Test.cls, *.test.js, HttpTransportTest.cls]\n"
        )
        self.assertEqual(verify_mod.parse_allowed_test_edits(wildcard_task), ["HttpTransportTest.cls"])

        # Case A: developer attempts self-unlock (adds allowed_test_edits not in HEAD) -> FROZEN_TEST_SELF_UNLOCK
        head_dev = "# Task\n- state: READY\n- role: developer\n## Scope\nFix transport.\n"
        edited_dev = (
            "# Task\n- state: PENDING_CHANGE\n- role: developer\n"
            "- allowed_test_edits: [src/main/default/classes/HttpTransportTest.cls]\n"
            "## Completion Record\n- test_changes: trying to self-unlock\n"
        )
        pol_self = verify_mod.collect_frozen_test_policy(
            staged_task_blobs={"tasks/done/20261202000001-bugfix-x.md": edited_dev},
            active_entries=[],
            head_reader=lambda _rel: head_dev,
            active_dir=empty_active,
        )
        self.assertEqual(pol_self["authorized_patterns"], [])
        self.assertEqual(pol_self["self_unlocked_patterns"], ["src/main/default/classes/HttpTransportTest.cls"])
        errs_self = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        Assert.areEqual(500, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
            authorized_patterns=pol_self["authorized_patterns"],
            self_unlocked_patterns=pol_self["self_unlocked_patterns"],
            has_test_changes_justification=pol_self["has_test_changes_justification"],
        )
        self.assertTrue(any("FROZEN_TEST_SELF_UNLOCK" in e for e in errs_self))

        # Case B: developer also cannot forge `- role: reviewer` on a task that was developer in HEAD
        forged_role = edited_dev.replace("- role: developer", "- role: reviewer")
        pol_forged = verify_mod.collect_frozen_test_policy(
            staged_task_blobs={"tasks/done/20261202000001-bugfix-x.md": forged_role},
            active_entries=[],
            head_reader=lambda _rel: head_dev,
            active_dir=empty_active,
        )
        self.assertEqual(pol_forged["authorized_patterns"], [])
        self.assertIn("src/main/default/classes/HttpTransportTest.cls", pol_forged["self_unlocked_patterns"])

        # Case C: Pre-authorized in HEAD by planner/reviewer + test_changes: -> PASS
        head_preauth = (
            "# Task\n- state: READY\n- role: developer\n"
            "- allowed_test_edits: [src/main/default/classes/HttpTransportTest.cls]\n"
            "## Scope\nPlanned v2 contract change.\n"
        )
        pol_preauth = verify_mod.collect_frozen_test_policy(
            staged_task_blobs={"tasks/done/20261202000002-feature-v2.md": edited_dev},
            active_entries=[],
            head_reader=lambda _rel: head_preauth,
            active_dir=empty_active,
        )
        self.assertEqual(pol_preauth["authorized_patterns"], ["src/main/default/classes/HttpTransportTest.cls"])
        self.assertEqual(pol_preauth["self_unlocked_patterns"], [])
        errs_preauth = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        Assert.areEqual(500, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
            authorized_patterns=pol_preauth["authorized_patterns"],
            self_unlocked_patterns=pol_preauth["self_unlocked_patterns"],
            has_test_changes_justification=pol_preauth["has_test_changes_justification"],
        )
        self.assertEqual(errs_preauth, [])

        # Case D: Direct-fix task newly authored by reviewer with allowed_test_edits + test_changes -> PASS
        reviewer_task = (
            "# Reviewer Direct Fix\n- state: PENDING_CHANGE\n- role: reviewer\n"
            "- allowed_test_edits: [HttpTransportTest.cls]\n"
            "## Completion Record\n- test_changes: Updated assertion to match approved v2 contract.\n"
        )
        pol_rev = verify_mod.collect_frozen_test_policy(
            staged_task_blobs={"tasks/done/20261202000003-bugfix-rev.md": reviewer_task},
            active_entries=[],
            head_reader=lambda _rel: None,
            active_dir=empty_active,
        )
        self.assertEqual(pol_rev["authorized_patterns"], ["HttpTransportTest.cls"])
        errs_rev = verify_mod.check_frozen_test_diff(
            rel_path="src/main/default/classes/HttpTransportTest.cls",
            added_lines=["        Assert.areEqual(500, res.statusCode);"],
            removed_lines=["        Assert.areEqual(200, res.statusCode);"],
            is_modified_existing=True,
            authorized_patterns=pol_rev["authorized_patterns"],
            self_unlocked_patterns=pol_rev["self_unlocked_patterns"],
            has_test_changes_justification=pol_rev["has_test_changes_justification"],
        )
        self.assertEqual(errs_rev, [])

    def test_blocked_wip_commit_detector(self) -> None:
        blocked_task = (
            "# Blocked Task\n"
            "- state: BLOCKED\n"
            "- review: NOT_REQUESTED\n"
            "- type: bugfix\n"
            "- blocker: FROZEN_TEST_CONFLICT HttpTransportTest.cls:48 vs Sheet 7\n"
            "## Scope\n"
        )
        blocked_no_reason = (
            "# Blocked Without Reason\n"
            "- state: BLOCKED\n"
            "- review: NOT_REQUESTED\n"
            "- type: bugfix\n"
            "## Scope\n"
        )
        pending_task = (
            "# Done Task\n"
            "- state: PENDING_CHANGE\n"
            "- review: ASYNC_REVIEW_DO_NOT_STOP\n"
            "- type: bugfix\n"
            "## Completion Record\n"
        )

        # Valid BLOCKED WIP on task/* branch -> True
        self.assertTrue(
            verify_mod.is_blocked_wip_commit(
                "task/20261202234000",
                {"tasks/todo/20261202234000-bugfix.md": blocked_task},
            )
        )
        self.assertTrue(
            verify_mod.is_blocked_wip_commit(
                "task/20261202234000",
                {"tasks/active/20261202234000-bugfix.md": blocked_task},
            )
        )
        # Never allowed on master / main / non-task branches
        self.assertFalse(
            verify_mod.is_blocked_wip_commit(
                "master",
                {"tasks/todo/20261202234000-bugfix.md": blocked_task},
            )
        )
        self.assertFalse(
            verify_mod.is_blocked_wip_commit(
                "main",
                {"tasks/active/20261202234000-bugfix.md": blocked_task},
            )
        )
        # Missing `- blocker:` header -> False
        self.assertFalse(
            verify_mod.is_blocked_wip_commit(
                "task/20261202234000",
                {"tasks/todo/20261202234000-bugfix.md": blocked_no_reason},
            )
        )
        # Mixed with a PENDING_CHANGE task -> False (cannot sneak completed task past npm run verify)
        self.assertFalse(
            verify_mod.is_blocked_wip_commit(
                "task/20261202234000",
                {
                    "tasks/todo/20261202234000-bugfix.md": blocked_task,
                    "tasks/done/20261202234001-other.md": pending_task,
                },
            )
        )

    def test_validate_workbench_task_branch_isolation(self) -> None:
        val_mod = _load_module("validate_workbench", SCRIPTS_DIR / "validate-workbench.py")
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / "tasks" / "todo").mkdir(parents=True)
            (fake_root / "tasks" / "active").mkdir(parents=True)
            (fake_root / "tasks" / "done").mkdir(parents=True)
            (fake_root / "docs").mkdir(parents=True)
            (fake_root / "ops").mkdir(parents=True)

            # Task already claimed to tasks/active/ on master, now marked PENDING_CHANGE on task/* branch
            active_task = fake_root / "tasks" / "active" / "20261203000001-bugfix.md"
            active_task.write_text(
                "# Feature Branch Task\n- state: PENDING_CHANGE\n- review: ASYNC_REVIEW_DO_NOT_STOP\n"
                "- type: bugfix\n## Completion Record\n- sources_used: none\n",
                encoding="utf-8",
            )
            # Historical milestone review still referencing tasks/todo/ should remain valid on master & task/*
            review_md = fake_root / "docs" / "milestone-review-20261202.md"
            review_md.write_text("[t1](../tasks/todo/20261203000001-bugfix.md)\n", encoding="utf-8")
            # Live dashboard ops/STATUS.md linking exact ../tasks/active/ path
            status_md = fake_root / "ops" / "STATUS.md"
            status_md.write_text("[t1](../tasks/active/20261203000001-bugfix.md)\n", encoding="utf-8")

            md_files = val_mod.collect_markdown_files(fake_root)
            # On task/* branch: PENDING_CHANGE in tasks/active/ passes, historical link passes
            self.assertEqual(val_mod.check_tasks(root=fake_root, is_task_branch=True), [])
            self.assertEqual(val_mod.check_links(md_files, root=fake_root, is_task_branch=True), [])

            # On master: PENDING_CHANGE in tasks/active/ MUST fail (must be moved to tasks/done/ on accept)
            master_task_errs = val_mod.check_tasks(root=fake_root, is_task_branch=False)
            self.assertTrue(any("INVALID_TASK_STATE" in e for e in master_task_errs), master_task_errs)
            # Historical review link STILL passes on master (immutable report)
            self.assertEqual(val_mod.check_links(md_files, root=fake_root, is_task_branch=False), [])

            # Live dashboard ops/STATUS.md pointing to wrong queue MUST fail on master
            status_md.write_text("[t1](../tasks/todo/20261203000001-bugfix.md)\n", encoding="utf-8")
            master_link_errs = val_mod.check_links(md_files, root=fake_root, is_task_branch=False)
            self.assertTrue(any("BROKEN_LINK ops/STATUS.md" in e for e in master_link_errs), master_link_errs)

            # Genuine broken link still fails everywhere
            review_md.write_text("[missing](../tasks/todo/nonexistent.md)\n", encoding="utf-8")
            broken_errs = val_mod.check_links(md_files, root=fake_root, is_task_branch=True)
            self.assertTrue(any("BROKEN_LINK" in e for e in broken_errs), broken_errs)

    def test_prepare_commit_msg_blocks_amend_over_master(self) -> None:
        hook_src = ROOT / "scripts" / "githooks" / "prepare-commit-msg"
        self.assertTrue(hook_src.exists())

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            hooks_dir = repo / "hooks"
            hooks_dir.mkdir()
            (hooks_dir / "prepare-commit-msg").write_bytes(hook_src.read_bytes())

            def _git(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["git", *args],
                    cwd=str(repo),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )

            self.assertEqual(_git("init", "-b", "master").returncode, 0)
            self.assertEqual(_git("config", "user.name", "Test").returncode, 0)
            self.assertEqual(_git("config", "user.email", "test@local").returncode, 0)
            self.assertEqual(_git("config", "core.hooksPath", str(hooks_dir)).returncode, 0)

            (repo / "a.txt").write_text("base\n", encoding="utf-8")
            self.assertEqual(_git("add", "a.txt").returncode, 0)
            self.assertEqual(_git("commit", "-m", "base on master").returncode, 0)
            master_sha = _git("rev-parse", "HEAD").stdout.strip()

            # Create feature branch at master HEAD (0 commits of its own)
            self.assertEqual(_git("checkout", "-b", "task/20261203000001").returncode, 0)
            (repo / "a.txt").write_text("feature edit\n", encoding="utf-8")
            self.assertEqual(_git("add", "a.txt").returncode, 0)

            # Attempting `git commit --amend --no-edit` MUST be blocked by prepare-commit-msg
            res_amend_master = _git("commit", "--amend", "--no-edit")
            self.assertNotEqual(res_amend_master.returncode, 0, res_amend_master.stdout + res_amend_master.stderr)
            self.assertIn("BLOCKED", res_amend_master.stderr + res_amend_master.stdout)
            self.assertEqual(_git("rev-parse", "HEAD").stdout.strip(), master_sha)

            # Plain commit succeeds, and amending the branch's OWN commit afterwards is allowed
            res_commit = _git("commit", "-m", "task(20261203000001)[code]: initial feature commit")
            self.assertEqual(res_commit.returncode, 0, res_commit.stdout + res_commit.stderr)
            (repo / "a.txt").write_text("feature edit 2\n", encoding="utf-8")
            self.assertEqual(_git("add", "a.txt").returncode, 0)
            res_amend_own = _git("commit", "--amend", "--no-edit")
            self.assertEqual(res_amend_own.returncode, 0, res_amend_own.stdout + res_amend_own.stderr)

    def test_shell_command_sanitization_and_legacy_ledger_compatibility(self) -> None:
        # Build synthetic local user path dynamically so this test file stays gitleaks-clean
        fake_root = Path("C:" + "\\Users\\" + "devuser\\proj\\qwen")
        raw_cmd = f"cd /d {fake_root} && npm run verify 2>&1"
        sanitized = tl.sanitize_shell_command(raw_cmd, root=fake_root)
        self.assertEqual(sanitized, "npm run verify 2>&1")
        self.assertNotIn("devuser", sanitized)

        other_cmd = f"python {'C:' + chr(92) + 'Users' + chr(92) + 'otheruser' + chr(92) + 'tool.py'}"
        sanitized_other = tl.sanitize_shell_command(other_cmd, root=fake_root)
        self.assertIn("<USER_HOME>", sanitized_other)
        self.assertNotIn("otheruser", sanitized_other)

        # Ledger ingestion via append_entry strips actual repo root automatically
        sid = "sess-sanitize-01"
        repo_cmd = f"cd /d {tl.ROOT} && npm run verify 2>&1"
        entry = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": repo_cmd},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        self.assertEqual(entry["target"], "npm run verify 2>&1")

        # Legacy ledger entry that still contains a raw `cd /d <ROOT> &&` prefix verifies cleanly against sanitized row
        legacy_by_token = {
            "EV-009-abc123": {
                "token": "EV-009-abc123",
                "category": "shell",
                "tool_name": "run_shell_command",
                "target": f"cd /d {tl.ROOT} && npm run verify 2>&1",
                "status": "PASS",
            }
        }
        errs, count = verify_mod.verify_lines(
            rel_path="tasks/active/sample.md",
            lines=["  - [EV-009-abc123] | run_shell_command | npm run verify 2>&1 | PASS"],
            by_token=legacy_by_token,
        )
        self.assertEqual(errs, [])
        self.assertEqual(count, 1)

    def test_verify_pass_clears_stale_ide_check_failures(self) -> None:
        sid = "sess-ide-clear-01"
        tl.record_ide_check(
            session_id=sid,
            rel_posix="src/main/default/classes/OrderApi.cls-meta.xml",
            passed=False,
            detail="MISSING_APEX_META OrderServiceTest.cls",
            ledger_dir=self.ledger_dir,
        )
        entries = tl.load_session_entries(sid, self.ledger_dir)
        self.assertEqual(
            tl.unresolved_ide_failures(entries, check_exists=False),
            ["src/main/default/classes/OrderApi.cls-meta.xml"],
        )

        # A subsequent passing full npm run verify clears stale prior IDE-CHECK FAILs
        tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": "npm run verify"},
            tool_response={"output": "Exit Code: 0"},
            ledger_dir=self.ledger_dir,
        )
        entries = tl.load_session_entries(sid, self.ledger_dir)
        self.assertEqual(tl.unresolved_ide_failures(entries, check_exists=False), [])

        # A new IDE-CHECK FAIL *after* verify still blocks until resolved
        tl.record_ide_check(
            session_id=sid,
            rel_posix="src/main/default/classes/OrderApi.cls",
            passed=False,
            detail="syntax error",
            ledger_dir=self.ledger_dir,
        )
        entries = tl.load_session_entries(sid, self.ledger_dir)
        self.assertEqual(
            tl.unresolved_ide_failures(entries, check_exists=False),
            ["src/main/default/classes/OrderApi.cls"],
        )

    def test_submit_verified_commit_receipt_validation(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def _git(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["git", *args],
                    cwd=str(repo),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )

            (repo / "src" / "main" / "default" / "classes").mkdir(parents=True)
            (repo / "scripts").mkdir(parents=True)
            (repo / ".gitignore").write_text("/.supervisor/\n", encoding="utf-8")
            (repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
            (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                "public with sharing class Demo {}\n", encoding="utf-8"
            )
            self.assertEqual(_git("init", "-b", "master").returncode, 0)
            self.assertEqual(_git("config", "user.name", "Test").returncode, 0)
            self.assertEqual(_git("config", "user.email", "test@local").returncode, 0)
            self.assertEqual(_git("add", "-A").returncode, 0)
            self.assertEqual(_git("commit", "-m", "baseline").returncode, 0)

            task_id = "20261203000001"
            branch = f"task/{task_id}"
            self.assertEqual(_git("checkout", "-b", branch).returncode, 0)
            demo_path = repo / "src" / "main" / "default" / "classes" / "Demo.cls"
            demo_path.write_text("public with sharing class Demo { public Integer x = 1; }\n", encoding="utf-8")
            self.assertEqual(_git("add", "src/main/default/classes/Demo.cls").returncode, 0)

            ldir = repo / ".supervisor" / "ledger"
            ver_entry = tl.append_entry(
                session_id="sess-submit",
                event_name="PostToolUse",
                tool_name="run_shell_command",
                tool_input={"command": "npm run verify"},
                tool_response={"exit_code": 0},
                status_override="PASS",
                ledger_dir=ldir,
            )
            nonce = "a" * 32
            head_sha = _git("rev-parse", "HEAD").stdout.strip()
            staged_tree = _git("write-tree").stdout.strip()
            now_ep = time.time()

            def _write_receipt(overrides: dict | None = None) -> Path:
                payload = {
                    "version": 1,
                    "nonce": nonce,
                    "branch": branch,
                    "task_id": task_id,
                    "head_sha": head_sha,
                    "staged_tree": staged_tree,
                    "staged_files": ["src/main/default/classes/Demo.cls"],
                    "verify_token": ver_entry["token"],
                    "created_at_epoch": now_ep,
                    "expires_at_epoch": now_ep + 120,
                }
                if overrides:
                    payload.update(overrides)
                rpath = repo / ".supervisor" / f"submit-verify-{nonce}.json"
                rpath.parent.mkdir(parents=True, exist_ok=True)
                rpath.write_text(json.dumps(payload), encoding="utf-8")
                return rpath

            # 1. Valid receipt passes (without consuming yet)
            _write_receipt()
            self.assertTrue(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )

            # 2. Invalid nonce format or missing receipt fails
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce="../bad", ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce="b" * 32, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )

            # 3. Expired TTL or oversized TTL fails
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 125, consume=False
                )
            )
            _write_receipt({"expires_at_epoch": now_ep + 600})
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )

            # 4. Non-verify ledger token (e.g. npm test) fails
            test_entry = tl.append_entry(
                session_id="sess-other",
                event_name="PostToolUse",
                tool_name="run_shell_command",
                tool_input={"command": "npm test"},
                tool_response={"exit_code": 0},
                status_override="PASS",
                ledger_dir=ldir,
            )
            _write_receipt({"verify_token": test_entry["token"]})
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )

            # 5. Dirty toolchain file (package.json) fails even if not staged
            _write_receipt()
            (repo / "package.json").write_text('{"name":"tampered"}\n', encoding="utf-8")
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )
            (repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")

            # 6. Tampered staged file (different git write-tree) fails
            demo_path.write_text("public with sharing class Demo { public Integer x = 999; }\n", encoding="utf-8")
            self.assertEqual(_git("add", "src/main/default/classes/Demo.cls").returncode, 0)
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )
            # Restore exact verified content & index
            demo_path.write_text("public with sharing class Demo { public Integer x = 1; }\n", encoding="utf-8")
            self.assertEqual(_git("add", "src/main/default/classes/Demo.cls").returncode, 0)

            # 7. Disallowed staged file (scripts/*) fails even if receipt matches tree
            (repo / "scripts" / "evil.py").write_text("print(1)\n", encoding="utf-8")
            self.assertEqual(_git("add", "scripts/evil.py").returncode, 0)
            _write_receipt({
                "staged_tree": _git("write-tree").stdout.strip(),
                "staged_files": ["scripts/evil.py", "src/main/default/classes/Demo.cls"],
            })
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )
            self.assertEqual(_git("reset", "HEAD", "--", "scripts/evil.py").returncode, 0)
            (repo / "scripts" / "evil.py").unlink()

            # 8. Single-use consumption deletes the receipt and blocks replay
            rpath = _write_receipt()
            self.assertTrue(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=True
                )
            )
            self.assertFalse(rpath.exists())
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=True
                )
            )

            # 9. An edit recorded in the same session AFTER verify_token invalidates reuse
            tl.append_entry(
                session_id="sess-submit",
                event_name="PostToolUse",
                tool_name="edit",
                tool_input={"file_path": "src/main/default/classes/Demo.cls"},
                tool_response={"ok": True},
                ledger_dir=ldir,
            )
            _write_receipt()
            self.assertFalse(
                verify_mod.is_submit_verified_commit(
                    root=repo, nonce=nonce, ledger_dir=ldir, now_epoch=now_ep + 5, consume=False
                )
            )

    def test_child_pending_change_inherits_root_session_evidence_only_when_root_verified(self) -> None:
        sid = "sess-child-submit"
        e_verify = tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": "npm run verify"},
            tool_response={"exit_code": 0, "output": "ok"},
            ledger_dir=self.ledger_dir,
        )
        root_rel = "tasks/active/20261129064600-feature-20261129053500-party-form-shell.md"
        child_rel = "tasks/active/20261129064600-01-feature-20261129064600-plan-remaining-work.md"
        child_content = (
            "# 20261129064600-01 — Plan remaining work\n"
            "- state: PENDING_CHANGE\n"
            "- role: developer\n"
            "- parent: 20261129064600\n"
            "## Completion Record\n"
            "- summary: Completed as part of root task 20261129064600.\n"
        )
        root_content_with_ev = (
            "# 20261129064600 — Party Form\n"
            "- state: PENDING_CHANGE\n"
            "- role: developer\n"
            "## Completion Record\n"
            f"- [{e_verify['token']}] | run_shell_command | npm run verify | PASS\n"
        )
        root_content_without_ev = (
            "# 20261129064600 — Party Form\n"
            "- state: PENDING_CHANGE\n"
            "- role: developer\n"
            "## Completion Record\n"
            "- summary: no tokens\n"
        )

        orig_read = verify_mod.read_staged_blob
        try:
            # 1. Child + verified root submitted together (note child sorts before root) -> PASS
            blobs = {child_rel: child_content, root_rel: root_content_with_ev}
            verify_mod.read_staged_blob = lambda p: blobs.get(p, "")
            errs_ok, stats_ok = verify_mod.verify_workspace(
                staged=False,
                files=[child_rel, root_rel],
                ledger_dir=self.ledger_dir,
                require_session=True,
                check_ide_exists=False,
            )
            self.assertEqual(errs_ok, [])
            self.assertEqual(stats_ok["tokens_verified"], 1)

            # 2. Standalone child without root -> STILL FAILS with MISSING_SESSION_EVIDENCE
            errs_standalone, _ = verify_mod.verify_workspace(
                staged=False,
                files=[child_rel],
                ledger_dir=self.ledger_dir,
                require_session=True,
                check_ide_exists=False,
            )
            self.assertTrue(any("MISSING_SESSION_EVIDENCE" in e and child_rel in e for e in errs_standalone))

            # 3. Child + root where root ALSO lacks tokens -> BOTH fail
            blobs_no_ev = {child_rel: child_content, root_rel: root_content_without_ev}
            verify_mod.read_staged_blob = lambda p: blobs_no_ev.get(p, "")
            errs_both, _ = verify_mod.verify_workspace(
                staged=False,
                files=[child_rel, root_rel],
                ledger_dir=self.ledger_dir,
                require_session=True,
                check_ide_exists=False,
            )
            self.assertEqual(len(errs_both), 2)
        finally:
            verify_mod.read_staged_blob = orig_read

    def test_preauthorized_test_edit_emits_allowed_notice_instead_of_frozen_warn(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("tool_ledger_hook_mod", SCRIPTS_DIR / "tool-ledger-hook.py")
        assert spec and spec.loader
        hook_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook_mod)

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init", "-b", "master"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True, capture_output=True)
            (repo / "tasks" / "active").mkdir(parents=True)
            (repo / "src" / "main" / "default" / "classes").mkdir(parents=True)
            (repo / "src" / "main" / "default" / "classes" / "HttpTransportTest.cls").write_text("@IsTest class HttpTransportTest {}", encoding="utf-8")
            (repo / "src" / "main" / "default" / "classes" / "OtherTest.cls").write_text("@IsTest class OtherTest {}", encoding="utf-8")
            task_path = repo / "tasks" / "active" / "20261202234000-bugfix-demo.md"
            task_path.write_text(
                "# Demo\n- state: IN_PROGRESS\n- role: developer\n- allowed_test_edits: [HttpTransportTest.cls]\n\n## Scope\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "checkout", "-b", "task/20261202234000"], cwd=repo, check=True, capture_output=True)

            # Locally self-unlocking OtherTest.cls (uncommitted) must NOT be treated as pre-authorized
            task_path.write_text(
                "# Demo\n- state: IN_PROGRESS\n- role: developer\n- allowed_test_edits: [HttpTransportTest.cls, OtherTest.cls]\n\n## Scope\n",
                encoding="utf-8",
            )

            self.assertTrue(hook_mod._is_preauthorized_test_edit("src/main/default/classes/HttpTransportTest.cls", root=repo))
            self.assertFalse(hook_mod._is_preauthorized_test_edit("src/main/default/classes/OtherTest.cls", root=repo))


if __name__ == "__main__":
    unittest.main()
