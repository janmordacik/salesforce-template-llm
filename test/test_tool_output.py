#!/usr/bin/env python3
"""Unit and end-to-end tests for tool output spill-to-file, out-view.py, and verify-failure auto-planning."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import tool_ledger as tl  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


task_guard = _load_module("task_guard_hook_for_out_tests", SCRIPTS_DIR / "task-guard-hook.py")
task_cli = _load_module("task_cli_for_out_tests", SCRIPTS_DIR / "task-cli.py")


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=merged,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


class RunToolOutTests(unittest.TestCase):
    def test_short_output_stays_inline_and_preserves_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / ".tool-out"
            env = {"HARNESS_TOOL_OUT_DIR": str(out_dir)}
            proc = _run(
                [
                    "node",
                    str(SCRIPTS_DIR / "run-tool-out.js"),
                    "short-ok",
                    "--",
                    sys.executable,
                    "-c",
                    "print('line1'); print('line2')",
                ],
                cwd=ROOT,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("line1", proc.stdout)
            self.assertNotIn("[TOOL-OUT]", proc.stdout)
            self.assertFalse(out_dir.exists())

    def test_long_output_spills_to_timestamped_file_and_prints_preview_on_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / ".tool-out"
            env = {"HARNESS_TOOL_OUT_DIR": str(out_dir)}
            py_code = (
                "import sys\n"
                "for i in range(1, 61):\n"
                "    print(f'detail row {i}')\n"
                "print('FAIL: AssertionError expected 1 received 2')\n"
                "sys.exit(3)\n"
            )
            proc = _run(
                [
                    "node",
                    str(SCRIPTS_DIR / "run-tool-out.js"),
                    "jest-sample",
                    "--",
                    sys.executable,
                    "-c",
                    py_code,
                ],
                cwd=ROOT,
                env=env,
            )
            self.assertEqual(proc.returncode, 3)
            self.assertIn("[TOOL-OUT] tool=jest-sample status=FAIL exit=3", proc.stdout)
            self.assertIn("AssertionError expected 1 received 2", proc.stdout)
            self.assertIn("inspect: npm run out --", proc.stdout)
            files = list(out_dir.glob("jest-sample-*.out"))
            self.assertEqual(len(files), 1)
            self.assertRegex(files[0].name, r"^jest-sample-\d{14}(?:-\d{2})?\.out$")
            content = files[0].read_text(encoding="utf-8")
            self.assertTrue(content.startswith("# tool=jest-sample status=FAIL exit=3"))
            self.assertIn("detail row 60", content)

    def test_raw_mode_bypasses_spilling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / ".tool-out"
            env = {"HARNESS_TOOL_OUT_DIR": str(out_dir), "HARNESS_TOOL_OUT_RAW": "1"}
            proc = _run(
                [
                    "node",
                    str(SCRIPTS_DIR / "run-tool-out.js"),
                    "raw-tool",
                    "--",
                    sys.executable,
                    "-c",
                    "for i in range(40): print(f'row-{i}')",
                ],
                cwd=ROOT,
                env=env,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertIn("row-39", proc.stdout)
            self.assertNotIn("[TOOL-OUT]", proc.stdout)
            self.assertFalse(out_dir.exists())


class OutViewTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self._tmp.name) / ".tool-out"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.env = {"HARNESS_TOOL_OUT_DIR": str(self.out_dir)}

        long_line = "X" * 500
        lines = [
            "# tool=verify status=FAIL exit=1 lines=110",
            "=== npm run validate:docs ===",
            "OK: validated 132 markdown files.",
            "=== npm run validate:docs: exit 0 ===",
            "",
            "=== npm run test ===",
            "PASS src/lwc/a/__tests__/a.test.js",
            "FAIL src/lwc/b/__tests__/b.test.js",
            "  ● partyForm › blocks AML risk 5",
            "    Expected: true",
            "    Received: false",
            f"longpayload={long_line}",
        ]
        for idx in range(1, 95):
            lines.append(f"filler line number {idx}")
        lines.append("=== npm run test: exit 1 ===")
        self.sample_name = "verify-20261206203000.out"
        (self.out_dir / self.sample_name).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _view(self, *args: str) -> subprocess.CompletedProcess[str]:
        return _run([sys.executable, str(SCRIPTS_DIR / "out-view.py"), *args], cwd=ROOT, env=self.env)

    def test_find_sections_errors_stats_and_latest_selector(self) -> None:
        res_find = self._view("find")
        self.assertEqual(res_find.returncode, 0, res_find.stderr)
        self.assertIn(self.sample_name, res_find.stdout)

        res_sec = self._view("sections", "latest:verify")
        self.assertEqual(res_sec.returncode, 0, res_sec.stderr)
        self.assertIn("[PASS] npm run validate:docs", res_sec.stdout)
        self.assertIn("[FAIL] npm run test", res_sec.stdout)
        self.assertIn("[FAIL] suite", res_sec.stdout)

        res_err = self._view("errors", "latest")
        self.assertEqual(res_err.returncode, 0, res_err.stderr)
        self.assertIn("FAIL src/lwc/b/__tests__/b.test.js", res_err.stdout)
        self.assertIn("Expected: true", res_err.stdout)

        res_stats = self._view("stats", self.sample_name, "filler")
        self.assertEqual(res_stats.returncode, 0, res_stats.stderr)
        self.assertIn("pattern /filler/i: 94 matching line(s)", res_stats.stdout)

    def test_hard_line_limit_and_char_truncation(self) -> None:
        res_head = self._view("head", self.sample_name, "-n", "200")
        self.assertEqual(res_head.returncode, 0, res_head.stderr)
        self.assertIn("[clamped to max 40 lines]", res_head.stdout)
        body_lines = [l for l in res_head.stdout.splitlines() if l.startswith("L")]
        self.assertEqual(len(body_lines), 40)
        long_emitted = [l for l in body_lines if "longpayload=" in l][0]
        self.assertIn("[+", long_emitted)
        self.assertLess(len(long_emitted), 340)

        res_slice = self._view("slice", self.sample_name, "50", "80")
        self.assertEqual(res_slice.returncode, 0, res_slice.stderr)
        self.assertIn("[clamped to max 40 lines]", res_slice.stdout)
        slice_lines = [l for l in res_slice.stdout.splitlines() if l.startswith("L")]
        self.assertEqual(len(slice_lines), 40)
        self.assertTrue(slice_lines[0].startswith("L0050:"))

    def test_grep_paging_and_path_traversal_rejection(self) -> None:
        res_grep = self._view("grep", self.sample_name, "filler line", "-n", "10", "--offset", "5")
        self.assertEqual(res_grep.returncode, 0, res_grep.stderr)
        self.assertIn("filler line number 6", res_grep.stdout)
        self.assertIn("next: --offset 15", res_grep.stdout)

        for bad_path in ("../package.json", "scripts/task-cli.py", str(ROOT / "package.json"), "not-an-out.txt"):
            res_bad = self._view("head", bad_path)
            self.assertNotEqual(res_bad.returncode, 0, f"Expected failure for {bad_path}")
            self.assertIn("out-view ERROR", res_bad.stderr)


class VerifyFailureAutoPlanAndGuardTests(unittest.TestCase):
    def _init_task_repo(self, root: Path, root_id: str = "20261206200000") -> None:
        import shutil

        _run(["git", "init", "-b", f"task/{root_id}"], cwd=root)
        _run(["git", "config", "user.name", "Test"], cwd=root)
        _run(["git", "config", "user.email", "test@example.com"], cwd=root)
        (root / "tasks" / "todo").mkdir(parents=True, exist_ok=True)
        (root / "tasks" / "active").mkdir(parents=True, exist_ok=True)
        (root / "tasks" / "done").mkdir(parents=True, exist_ok=True)
        (root / "src").mkdir(parents=True, exist_ok=True)
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        for helper in ("harness_config.py", "task-cli.py", "task_run_tracker.py", "tool_ledger.py"):
            shutil.copy2(SCRIPTS_DIR / helper, root / "scripts" / helper)
        task_text = (
            f"# {root_id} — Sample LWC Task\n\n"
            "- created_at: 2026-12-06T20:00:00+01:00\n"
            "- type: feature\n"
            "- role: developer\n"
            "- state: IN_PROGRESS\n"
            "- review: NOT_REQUESTED\n"
            "- parent: 20261129053500\n"
            "- depends_on: none\n"
            "- estimated_total_lines: 240\n"
            f"- branch: task/{root_id}\n\n"
            "## Objective\n\nImplement sample component.\n\n"
            "## Scope\n\n1. `src/a.js` — step A\n2. `src/b.js` — step B\n\n"
            "## Acceptance Criteria\n\n- Tests pass.\n"
        )
        (root / "tasks" / "active" / f"{root_id}-feature-20261129053500-sample-task.md").write_text(
            task_text, encoding="utf-8"
        )
        _run(["git", "add", "-A"], cwd=root)
        _run(["git", "commit", "-m", "init"], cwd=root)

    def _run_task_cli(self, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return _run([sys.executable, str(root / "scripts" / "task-cli.py"), *args], cwd=root)

    def _append_shell(self, sid: str, ledger_dir: Path, cmd: str, status: str) -> None:
        tl.append_entry(
            session_id=sid,
            event_name="PostToolUseFailure" if status == "FAIL" else "PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": cmd},
            tool_response={"exitCode": 1 if status == "FAIL" else 0},
            error_text="failed" if status == "FAIL" else "",
            ledger_dir=ledger_dir,
        )

    def _append_edit(self, sid: str, ledger_dir: Path, path: str) -> None:
        tl.append_entry(
            session_id=sid,
            event_name="PostToolUse",
            tool_name="edit",
            tool_input={"file_path": path},
            tool_response={"ok": True},
            ledger_dir=ledger_dir,
        )

    def test_guard_blocks_raw_tool_out_reads_and_allows_out_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_task_repo(root)
            for bad_cmd in (
                "Get-Content .tool-out/verify-20261206.out",
                "cat .tool-out/verify-20261206.out",
                "rg ERROR .tool-out/verify-20261206.out",
                "npm run out -- find; cat .tool-out/verify-20261206.out",
                "npm run out -- errors verify-20261207045758.out | sections latest",
                "npm run out -- errors latest && npm run out -- sections latest",
                "npm run out -- errors latest 2>&1 | head -50",
                "npm run out -- errors latest > dump.txt 2>&1",
                "npm run out -- errors latest && dir 2>&1",
            ):
                decision = task_guard.check_pre_tool_use(
                    {"tool_name": "run_shell_command", "tool_input": {"command": bad_cmd}},
                    root=root,
                    branch="task/20261206200000",
                )
                self.assertIsNotNone(decision, f"Expected block for: {bad_cmd}")
                self.assertEqual(decision.get("decision"), "block")
                self.assertIn(".tool-out/", decision.get("reason", ""))
                self.assertNotIn("| sections latest", decision.get("reason", ""))

            for ok_cmd in (
                "npm run out -- errors latest:verify",
                "npm run out -- errors latest 2>&1",
                "python scripts/out-view.py errors latest 2>&1",
                "npm run task:subtask-next 2>&1",
                "npm run task:subtask-done -- 20261206200000-01 2>&1",
            ):
                ok_decision = task_guard.check_pre_tool_use(
                    {"tool_name": "run_shell_command", "tool_input": {"command": ok_cmd}},
                    root=root,
                    branch="task/20261206200000",
                )
                self.assertIsNone(ok_decision, f"Expected allow for: {ok_cmd}, got {ok_decision}")

            chained_subtask = task_guard.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": "npm run task:subtask-next 2>&1 && dir"}},
                root=root,
                branch="task/20261206200000",
            )
            self.assertIsNotNone(chained_subtask)
            self.assertEqual(chained_subtask.get("decision"), "block")

            edit_decision = task_guard.check_pre_tool_use(
                {"tool_name": "edit", "tool_input": {"file_path": ".tool-out/verify-20261206.out"}},
                root=root,
                branch="task/20261206200000",
            )
            self.assertIsNotNone(edit_decision)
            self.assertEqual(edit_decision.get("decision"), "block")

    def test_three_verify_failures_auto_create_mandatory_planner_and_forbid_no_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root_id = "20261206200000"
            self._init_task_repo(root, root_id=root_id)
            ledger_dir = root / ".supervisor" / "ledger"
            sid = "sess-auto-plan-01"

            # 2 failures with interleaved edits + git diff + npm run out -> NOT triggered yet.
            self._append_shell(sid, ledger_dir, "npm run verify", "FAIL")
            self._append_shell(sid, ledger_dir, "npm run out -- errors latest:verify", "PASS")
            self._append_edit(sid, ledger_dir, "src/a.js")
            self._append_shell(sid, ledger_dir, "npm run verify", "FAIL")
            self._append_shell(sid, ledger_dir, "git diff --stat", "PASS")

            before_3rd = task_guard.check_pre_tool_use(
                {
                    "session_id": sid,
                    "tool_name": "edit",
                    "tool_input": {"file_path": "src/a.js"},
                },
                root=root,
                ledger_dir=ledger_dir,
                branch=f"task/{root_id}",
            )
            self.assertIsNone(before_3rd)
            self.assertEqual(list((root / "tasks" / "todo").glob(f"{root_id}-*.md")), [])

            # 3rd verification failure (still with read-only git status afterwards) -> triggers auto-planner!
            self._append_edit(sid, ledger_dir, "src/a.js")
            self._append_shell(sid, ledger_dir, "npm test", "FAIL")
            self._append_shell(sid, ledger_dir, "git status --short", "PASS")

            on_3rd = task_guard.check_pre_tool_use(
                {
                    "session_id": sid,
                    "tool_name": "edit",
                    "tool_input": {"file_path": "src/a.js"},
                },
                root=root,
                ledger_dir=ledger_dir,
                branch=f"task/{root_id}",
            )
            self.assertIsNotNone(on_3rd)
            # Must block edits via PLANNING_ONLY (NOT terminate session with continue: False)
            self.assertEqual(on_3rd.get("decision"), "block")
            self.assertNotIn("continue", on_3rd)
            reason = on_3rd.get("reason", "")
            self.assertIn("PLANNING_ONLY", reason)
            self.assertIn("NO_SPLIT_REQUIRED", reason)
            self.assertIn("`title`, `artifact`", reason)
            self.assertIn("not a directory", reason)
            self.assertIn("`acceptance`", reason)
            self.assertIn(f"npm run task:subtask-done -- {root_id}-01", reason)

            # Under PLANNING_ONLY, harmless `2>&1` on allowed read-only & recovery CLI must pass.
            for fenced_ok in (
                "npm run task:subtask-next 2>&1",
                "npm run task:status 2>&1",
                "git status --short 2>&1",
                "npm run out -- errors latest 2>&1",
            ):
                fenced_res = task_guard.check_pre_tool_use(
                    {
                        "session_id": sid,
                        "tool_name": "run_shell_command",
                        "tool_input": {"command": fenced_ok},
                    },
                    root=root,
                    ledger_dir=ledger_dir,
                    branch=f"task/{root_id}",
                )
                self.assertIsNone(fenced_res, f"Expected allow under PLANNING_ONLY for: {fenced_ok}, got {fenced_res}")

            planners = list((root / "tasks" / "todo").glob(f"{root_id}-01-*.md"))
            self.assertEqual(len(planners), 1)
            planner_text = planners[0].read_text(encoding="utf-8")
            self.assertIn("- subtask_kind: planning", planner_text)
            self.assertIn("- plan_trigger: verify_failures", planner_text)

            # While planner is open, `npm run out` remains allowed under write-fence.
            out_allowed = task_guard.check_pre_tool_use(
                {
                    "session_id": sid,
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run out -- errors latest:verify"},
                },
                root=root,
                ledger_dir=ledger_dir,
                branch=f"task/{root_id}",
            )
            self.assertIsNone(out_allowed)

            # Activate planner via task-cli subtask-next, then verify NO_SPLIT_REQUIRED is rejected!
            res_next = self._run_task_cli(root, "subtask-next")
            self.assertEqual(res_next.returncode, 0, res_next.stderr)
            res_no_split = self._run_task_cli(
                root,
                "subtask-done",
                f"{root_id}-01",
                "--summary",
                "NO_SPLIT_REQUIRED: trying to skip decomposition after repeated failures",
            )
            self.assertEqual(res_no_split.returncode, 1)
            self.assertIn("NO_SPLIT_FORBIDDEN_AFTER_FAILURES", res_no_split.stderr)

            # Providing a real 2-subtask batch succeeds and lets the planner close cleanly.
            plan_json = json.dumps({
                "steps": [
                    {"id": "S1", "title": "Fix part A", "artifact": "src/a.js#init"},
                    {"id": "S2", "title": "Fix part B", "artifact": "src/b.js#render"},
                ],
                "subtasks": [
                    {
                        "title": "Fix A logic",
                        "description": "Isolate and fix part A.",
                        "step_ids": ["S1"],
                        "acceptance": ["Unit test A passes."],
                        "estimated_total_lines": 40,
                    },
                    {
                        "title": "Fix B logic",
                        "description": "Isolate and fix part B.",
                        "step_ids": ["S2"],
                        "acceptance": ["Unit test B passes."],
                        "estimated_total_lines": 40,
                    },
                ],
            })
            res_batch = self._run_task_cli(root, "subtask-create-batch", "--plan-json", plan_json)
            self.assertEqual(res_batch.returncode, 0, res_batch.stderr)
            res_done = self._run_task_cli(root, "subtask-done", f"{root_id}-01")
            self.assertEqual(res_done.returncode, 0, res_done.stderr)

    def test_passing_verification_resets_failure_streak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root_id = "20261206200001"
            self._init_task_repo(root, root_id=root_id)
            ledger_dir = root / ".supervisor" / "ledger"
            sid = "sess-auto-plan-reset"

            self._append_shell(sid, ledger_dir, "npm run verify", "FAIL")
            self._append_shell(sid, ledger_dir, "npm run verify", "FAIL")
            self._append_shell(sid, ledger_dir, "npm run verify", "PASS")
            self._append_shell(sid, ledger_dir, "npm test", "FAIL")
            self._append_shell(sid, ledger_dir, "npm test", "FAIL")

            decision = task_guard.check_pre_tool_use(
                {"session_id": sid, "tool_name": "edit", "tool_input": {"file_path": "src/a.js"}},
                root=root,
                ledger_dir=ledger_dir,
                branch=f"task/{root_id}",
            )
            self.assertIsNone(decision)
            self.assertEqual(list((root / "tasks" / "todo").glob(f"{root_id}-*.md")), [])


class ApexRenmyFailurePreviewTests(unittest.TestCase):
    SAMPLE_RENMY_OUTPUT = [
        "  [14/75] ✓ HttpTransportTest.postKeepsCallerAssignedRequestId <1ms",
        "  [15/75] ✗ HttpTransportTest.postSendsSharedHeadersAndReturnsData 1ms",
        "             → Assertion Failed: Nullable object asserted with non null value: Suc...",
        "  [16/75] ✓ HttpTransportTest.postSkipsCertificateAndEmptyHeadersWhileTesting 1ms",
        "",
        "Failed Tests:",
        "",
        "  HttpTransportTest.postSendsSharedHeadersAndReturnsData",
        "    Assertion Failed: Nullable object asserted with non null value:",
        "    Successful callout must not record a technical error,",
        "    ex=System.JSONException: Illegal value for boolean: 0 at [line:1,",
        "    column:74]",
        "",
        "    Class.HttpTransportTest.postSendsSharedHeadersAndReturnsData: line 54, column 1",
        "│  Tests: 75 total, 74 passed, 1 failed (98%)        │",
        "✗ 1 test(s) failed",
    ]

    def test_verify_preview_and_summary_include_failing_apex_test_name_and_stack_line(self) -> None:
        verify_mod = _load_module("verify_for_out_tests", SCRIPTS_DIR / "verify.py")

        summary = verify_mod._pick_step_summary(self.SAMPLE_RENMY_OUTPUT, 1)
        self.assertIn("HttpTransportTest.postSendsSharedHeadersAndReturnsData", summary)

        preview = verify_mod._extract_failure_preview(self.SAMPLE_RENMY_OUTPUT, 6)
        preview_text = "\n".join(line for _, line in preview)
        self.assertIn("✗ HttpTransportTest.postSendsSharedHeadersAndReturnsData", preview_text)
        self.assertIn("Assertion Failed:", preview_text)
        self.assertIn("Class.HttpTransportTest.postSendsSharedHeadersAndReturnsData: line 54", preview_text)
        self.assertNotIn("postKeepsCallerAssignedRequestId", preview_text)

        # Passing counts ("0 failed") must not match FAILURE_LINE_RE.
        self.assertIsNone(verify_mod.FAILURE_LINE_RE.search("Tests: 75 total, 75 passed, 0 failed (100%)"))

    def test_out_view_errors_matches_renmy_ballot_x_and_stack_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / ".tool-out"
            out_dir.mkdir(parents=True)
            log = out_dir / "verify-20261207191500.out"
            log.write_text("# tool=verify status=FAIL exit=1\n" + "\n".join(self.SAMPLE_RENMY_OUTPUT) + "\n", encoding="utf-8")
            proc = _run(
                [sys.executable, str(SCRIPTS_DIR / "out-view.py"), "errors", log.name, "-C", "0"],
                cwd=ROOT,
                env={"HARNESS_TOOL_OUT_DIR": str(out_dir)},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("✗ HttpTransportTest.postSendsSharedHeadersAndReturnsData", proc.stdout)
            self.assertIn("Class.HttpTransportTest.postSendsSharedHeadersAndReturnsData: line 54", proc.stdout)

    def test_run_tool_out_preview_includes_renmy_failing_test_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / ".tool-out"
            py_lines = [f"print('  [{i}/75] ✓ PassingTest.m{i} 1ms')" for i in range(1, 35)]
            py_lines.append("print('  [35/75] ✗ HttpTransportTest.postSendsSharedHeadersAndReturnsData 1ms')")
            py_lines.append("print('    Assertion Failed: expected null')")
            py_lines.append("print('    Class.HttpTransportTest.postSendsSharedHeadersAndReturnsData: line 54, column 1')")
            py_lines.append("import sys; sys.exit(1)")
            proc = _run(
                [
                    "node",
                    str(SCRIPTS_DIR / "run-tool-out.js"),
                    "test-apex",
                    "--",
                    sys.executable,
                    "-c",
                    "\n".join(py_lines),
                ],
                cwd=ROOT,
                env={"HARNESS_TOOL_OUT_DIR": str(out_dir), "PYTHONUTF8": "1"},
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("[TOOL-OUT] tool=test-apex status=FAIL exit=1", proc.stdout)
            self.assertIn("HttpTransportTest.postSendsSharedHeadersAndReturnsData", proc.stdout)
            self.assertIn("line 54", proc.stdout)


class HookTamperReadOnlyConfigTests(unittest.TestCase):
    def test_readonly_git_config_get_hooks_path_allowed_while_writes_stay_blocked(self) -> None:
        guard = _load_module("task_guard_for_hooks_path_tests", SCRIPTS_DIR / "task-guard-hook.py")
        for allowed in (
            "git config --get core.hooksPath",
            "git config --get-all core.hooksPath",
            "git config --show-origin --get core.hooksPath",
            "git config --get core.hooksPath 2>&1",
        ):
            decision = guard.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": allowed}},
                root=ROOT,
                branch="master",
            )
            self.assertIsNone(decision, f"Read-only hooksPath query should be allowed: {allowed}")

        for blocked in (
            "git config core.hooksPath /dev/null",
            "git config --unset core.hooksPath",
            "git config --get core.hooksPath && git config core.hooksPath .",
            "git config --get core.hooksPath; rm -f scripts/githooks/pre-commit",
            "npm run hooks:off",
        ):
            decision = guard.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": blocked}},
                root=ROOT,
                branch="master",
            )
            self.assertIsNotNone(decision, f"Mutating/chained hook command must stay blocked: {blocked}")
            self.assertEqual(decision.get("decision"), "block")


class Round6HarnessPolishTests(unittest.TestCase):
    def test_out_view_grep_allows_quoted_regex_alternation_but_blocks_pipes_and_substitutions(self) -> None:
        guard = _load_module("task_guard_for_r6_tests", SCRIPTS_DIR / "task-guard-hook.py")
        for allowed in (
            'npm run out -- grep test-20261208063526.out "FAIL|●|TypeError|Error:" 2>&1',
            r'npm run out -- grep test-20261208063526.out "FAIL\|●\|TypeError\|Error:" 2>&1',
            "npm run out -- grep latest 'Expected:|Received:'",
            "python scripts/out-view.py grep latest \"FAIL|AssertionError\" 2>&1",
        ):
            decision = guard.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": allowed}},
                root=ROOT,
                branch="task/20261129064600",
            )
            self.assertIsNone(decision, f"Quoted regex in out grep should be allowed: {allowed}")

        for blocked in (
            'npm run out -- grep latest "FAIL|Error" | head -20',
            'npm run out -- grep latest "FAIL|Error" && npm run out -- tail latest',
            'npm run out -- grep latest "$(whoami)"',
            'npm run out -- grep latest "`id`"',
            'npm run out -- grep latest "unclosed | head',
            "npm run out -- errors latest | sections latest",
        ):
            decision = guard.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": blocked}},
                root=ROOT,
                branch="task/20261129064600",
            )
            self.assertIsNotNone(decision, f"Unquoted pipe/chain/subshell must stay blocked: {blocked}")
            self.assertEqual(decision.get("decision"), "block")

    def test_out_view_errors_skips_node_modules_and_passing_jest_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / ".tool-out"
            out_dir.mkdir(parents=True, exist_ok=True)
            log = out_dir / "test-20261208075725.out"
            lines = [
                "# tool=test status=FAIL exit=1 lines=40",
                "FAIL src/main/default/lwc/partyForm/__tests__/partyForm.test.js",
                "  partyForm shell",
                "    √ blocks with errorUnacceptable for RiskProfile 5 (3 ms)",
                "    √ skips blocking for RiskProfile 5 with exception (2 ms)",
                "    error modal",
                "      × opens error modal on button click (18 ms)",
            ]
            for idx in range(15):
                lines.append(f"      at patchChildren (node_modules/@lwc/engine-dom/dist/index.cjs.js:{5000 + idx}:9)")
                lines.append(f"      at node_modules/@lwc/engine-dom/dist/index.cjs.js:{7800 + idx}:17")
            lines.extend(
                [
                    "      242 | // No blocking message for the exception case.",
                    "  ● partyForm shell › error modal › opens error modal on button click",
                    "    TypeError: element.onOpenErrorModal is not a function",
                    "    Expected: true",
                    "    Received: false",
                    "      at Object.onOpenErrorModal (src/main/default/lwc/partyForm/__tests__/partyForm.test.js:339:21)",
                    "Tests:       1 failed, 2 passed, 3 total",
                ]
            )
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")

            proc = _run(
                [sys.executable, str(SCRIPTS_DIR / "out-view.py"), "errors", log.name, "-C", "0"],
                cwd=ROOT,
                env={"HARNESS_TOOL_OUT_DIR": str(out_dir)},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("node_modules/@lwc", proc.stdout)
            self.assertNotIn("√ blocks with errorUnacceptable", proc.stdout)
            self.assertNotIn("// No blocking message for the exception case", proc.stdout)
            self.assertIn("× opens error modal on button click", proc.stdout)
            self.assertIn("● partyForm shell", proc.stdout)
            self.assertIn("TypeError: element.onOpenErrorModal is not a function", proc.stdout)
            self.assertIn("Expected: true", proc.stdout)
            self.assertIn("Received: false", proc.stdout)


if __name__ == "__main__":
    unittest.main()
