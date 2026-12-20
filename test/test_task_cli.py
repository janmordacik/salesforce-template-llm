#!/usr/bin/env python3
"""End-to-end tests for deterministic scripts/task-cli.py and scripts/task-guard-hook.py."""

from __future__ import annotations

import importlib.util
import json
import os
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


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


task_cli = _load("task_cli", SCRIPTS_DIR / "task-cli.py")
guard_hook = _load("task_guard_hook", SCRIPTS_DIR / "task-guard-hook.py")
val_mod = _load("validate_workbench", SCRIPTS_DIR / "validate-workbench.py")


class TaskGuardHookTests(unittest.TestCase):
    def test_blocks_direct_task_and_dashboard_edits_allows_src_and_topic_docs(self) -> None:
        for path in (
            "ops/STATUS.md",
            "ops/KANBAN.md",
            "ops/JOURNAL.md",
            "ops/STATS.md",
            "worker/WORKBENCH.md",
            "tasks/ROOT.md",
            "tasks/todo/20261202234000-bugfix.md",
            "tasks/active/20261202234000-bugfix.md",
            "tasks/done/20261129061410-feature.md",
            "docs/milestone-review-20261202.md",
        ):
            res = guard_hook.check_pre_tool_use(
                {"tool_name": "edit", "tool_input": {"file_path": str(ROOT / path)}},
                root=ROOT,
            )
            self.assertIsNotNone(res, f"Expected block for {path}")
            self.assertEqual(res["decision"], "block")
            self.assertIn("task:claim", res["reason"])

        for allowed in (
            "src/main/default/classes/AccountSearchService.cls",
            "stubs/main/default/classes/Exceptions.cls",
            "docs/api-lookup.md",
        ):
            # Allowed on a task/* feature branch
            res_task = guard_hook.check_pre_tool_use(
                {"tool_name": "edit", "tool_input": {"file_path": str(ROOT / allowed)}},
                root=ROOT,
                branch="task/20261202234000",
            )
            self.assertIsNone(res_task, f"Should allow edit to {allowed} on task branch")

            # Blocked on master / main until the agent claims the task branch through task-cli.
            for protected_branch in ("master", "main"):
                res_master = guard_hook.check_pre_tool_use(
                    {"tool_name": "edit", "tool_input": {"file_path": str(ROOT / allowed)}},
                    root=ROOT,
                    branch=protected_branch,
                )
                self.assertIsNotNone(res_master, f"Expected block for {allowed} on {protected_branch}")
                self.assertEqual(res_master["decision"], "block")
                self.assertIn("task:claim", res_master["reason"])

    def test_blocks_raw_git_mv_amend_push_allows_task_cli(self) -> None:
        for bad_cmd in (
            "git mv tasks/todo/foo.md tasks/active/foo.md",
            "git commit --amend --no-edit",
            "git push origin master",
            "echo x > ops/STATUS.md",
            "Set-Content tasks/ROOT.md foo",
            "echo x > jest.config.js",
            "npm run task:accept -- 20261203180500 --review ACCEPTED",
            "npm run task:requeue -- 20261203180500",
            "npm run deploy:org",
            "python scripts/task-cli.py accept 20261203180500 --review ACCEPTED",
            "python scripts/task-cli.py requeue 20261203180500",
            "python scripts/validate-org.py --deploy",
            "git merge task/20261203180500 --ff-only",
            "git rebase master",
            "git cherry-pick 11a90f8",
            "git checkout -b task/20261202234000",
            "git switch -c task/20261202234000",
            "git branch -d task/20261203180500",
            "npm run task:status && npm run task:accept -- 20261203180500",
            "npm run task:claim -- 20261202234000 && git merge task/20261203180500",
            "npm run task:subtask-next && git commit -m rogue",
            "npm run task:subtask-create-batch -- --plan-json '{}' && git status",
            "npm run task:subtask-next > tasks/active/20261203000001-01-feature-task.md",
            "python scripts/task-cli.py --repo-root C:/other subtask-create 20261203000001 --type feature",
            "python scripts/task-cli.py subtask-create 20261203000001 --type feature --title \"$(git branch -D master)\"",
            "python scripts/task-cli.py subtask-next`git checkout master`",
        ):
            res = guard_hook.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": bad_cmd}},
                root=ROOT,
            )
            self.assertIsNotNone(res, f"Expected block for `{bad_cmd}`")
            self.assertEqual(res["decision"], "block")

        for ok_cmd in (
            "npm run task:status",
            "python scripts/task-cli.py status",
            "npm run task:subtask-next",
            "npm run task:subtask-plan",
            "npm run task:subtask-create-batch -- --plan-json '{\"steps\":[]}'",
            "npm run task:subtask-done -- 20261203000001-01",
            "python scripts/task-cli.py subtask-next",
            "npm run verify",
            "npm run validate:org",
            "git status --short",
        ):
            res = guard_hook.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": ok_cmd}},
                root=ROOT,
            )
            self.assertIsNone(res, f"Should allow `{ok_cmd}`")

    def test_blocks_adversarial_bypasses_allows_legitimate_cli(self) -> None:
        for bad_path in (
            "_update_state.py",
            "_remove_completion_record.py",
            "scripts/task-cli.py",
            ".gitleaks.toml",
            "QWEN.md",
            "jest.config.js",
            "tsconfig.json",
            "lwc-paths.tsconfig.json",
            ".forceignore",
            "sfdx-project.json",
        ):
            res = guard_hook.check_pre_tool_use(
                {"tool_name": "write_file", "tool_input": {"file_path": str(ROOT / bad_path)}},
                root=ROOT,
                branch="task/20261202234000",
            )
            self.assertIsNotNone(res, f"Expected write_file block for {bad_path}")
            self.assertEqual(res["decision"], "block")

        for bad_cmd in (
            r"move scripts\githooks\pre-commit scripts\githooks\pre-commit.bak",
            "git config core.hooksPath /tmp/none",
            "npm run hooks:off",
            "git commit --no-verify -m bypass",
            "git commit -n -m bypass",
            "git commit -m direct-commit-bypass",
            "git branch -f task/20261202234000 HEAD",
            "git reset --hard HEAD~1",
            "python _update_state.py",
            "python -c \"open('tasks/active/foo.md', 'w').write('x')\"",
            "node -e \"require('fs').writeFileSync('jest.config.js', '')\"",
            "npm run task:status && move scripts/githooks/pre-commit scripts/githooks/pre-commit.bak",
        ):
            res = guard_hook.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": bad_cmd}},
                root=ROOT,
            )
            self.assertIsNotNone(res, f"Expected shell block for `{bad_cmd}`")
            self.assertEqual(res["decision"], "block")

        for ok_cmd in (
            f"cd /d {ROOT} && npm run task:status",
            "npm run task:claim -- 20261202234000",
            "npm run task:submit -- 20261202234000 --summary fix --sources KB-APEX-005",
            "npm run task:block -- 20261202234000 --blocker FROZEN_TEST_CONFLICT",
            "python scripts/task-cli.py claim 20261202234000",
            "python scripts/task-cli.py submit 20261202234000 --summary fix --sources KB-APEX-005",
            "python scripts/task-cli.py block 20261202234000 --blocker FROZEN_TEST_CONFLICT",
            "git checkout HEAD -- src/main/default/classes/HttpTransportTest.cls",
            "python -c \"import openpyxl; print(openpyxl.__version__)\"",
            "python scripts/validate-workbench.py",
        ):
            res = guard_hook.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": ok_cmd}},
                root=ROOT,
            )
            self.assertIsNone(res, f"Should allow legitimate `{ok_cmd}`")

    def test_circuit_breaker_trips_and_resets_on_pass(self) -> None:
        tl = _load("tool_ledger", SCRIPTS_DIR / "tool_ledger.py")
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            sid = "sess-cb-01"
            # 2 consecutive task:submit failures -> NOT yet tripped
            for _ in range(2):
                tl.append_entry(
                    session_id=sid,
                    event_name="PostToolUseFailure",
                    tool_name="run_shell_command",
                    tool_input={"command": "npm run task:submit -- 20261202234000"},
                    error_text="Exit Code: 1",
                    ledger_dir=ldir,
                )
            self.assertIsNone(
                guard_hook.check_pre_tool_use(
                    {"session_id": sid, "tool_name": "run_shell_command", "tool_input": {"command": "npm run verify"}},
                    root=ROOT,
                    ledger_dir=ldir,
                )
            )
            # 3rd consecutive task-cli failure -> trips circuit breaker with continue=False
            tl.append_entry(
                session_id=sid,
                event_name="PostToolUseFailure",
                tool_name="run_shell_command",
                tool_input={"command": "npm run task:block -- 20261202234000"},
                error_text="Exit Code: 1",
                ledger_dir=ldir,
            )
            tripped = guard_hook.check_pre_tool_use(
                {"session_id": sid, "tool_name": "edit", "tool_input": {"file_path": str(ROOT / "src/a.cls")}},
                root=ROOT,
                ledger_dir=ldir,
            )
            self.assertIsNotNone(tripped)
            self.assertIs(tripped.get("continue"), False)
            self.assertNotIn("decision", tripped)
            self.assertIn("CIRCUIT_BREAKER", tripped["stopReason"])

            # A passing shell entry resets the consecutive failure counter
            tl.append_entry(
                session_id=sid,
                event_name="PostToolUse",
                tool_name="run_shell_command",
                tool_input={"command": "npm run verify"},
                tool_response={"exit_code": 0},
                ledger_dir=ldir,
            )
            self.assertIsNone(
                guard_hook.check_pre_tool_use(
                    {"session_id": sid, "tool_name": "run_shell_command", "tool_input": {"command": "git status"}},
                    root=ROOT,
                    ledger_dir=ldir,
                )
            )

    def test_circuit_breaker_allows_productive_edit_verify_cycles_and_recovers_on_user_turn(self) -> None:
        tl = _load("tool_ledger", SCRIPTS_DIR / "tool_ledger.py")
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp) / "ledger"
            transcript = Path(tmp) / "chat.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"parts": [{"text": "start work"}]}}) + "\n",
                encoding="utf-8",
            )
            sid = "sess-cb-prod"

            # 6 cycles of (edit OK -> npm run verify FAIL), reproducing Run 3l PMD convergence:
            # must NOT false-trip because each failure followed productive source edits.
            for idx in range(6):
                tl.append_entry(
                    session_id=sid,
                    event_name="PostToolUse",
                    tool_name="edit",
                    tool_input={"file_path": str(ROOT / "src/main/default/classes/OrderService.cls")},
                    tool_response={"ok": True},
                    ledger_dir=ldir,
                )
                tl.append_entry(
                    session_id=sid,
                    event_name="PostToolUseFailure",
                    tool_name="run_shell_command",
                    tool_input={"command": "npm run verify"},
                    error_text=f"Exit Code: 1 (cycle {idx + 1})",
                    ledger_dir=ldir,
                )
            self.assertIsNone(
                guard_hook.check_pre_tool_use(
                    {
                        "session_id": sid,
                        "transcript_path": str(transcript),
                        "tool_name": "edit",
                        "tool_input": {"file_path": str(ROOT / "src/main/default/classes/OrderService.cls")},
                    },
                    root=ROOT,
                    ledger_dir=ldir,
                    branch="task/20990101000001",
                )
            )

            # Reaching the upper safety cap (12 consecutive shell failures even with edits) DOES trip.
            for idx in range(6, 12):
                tl.append_entry(
                    session_id=sid,
                    event_name="PostToolUse",
                    tool_name="edit",
                    tool_input={"file_path": str(ROOT / "src/main/default/classes/OrderService.cls")},
                    tool_response={"ok": True},
                    ledger_dir=ldir,
                )
                tl.append_entry(
                    session_id=sid,
                    event_name="PostToolUseFailure",
                    tool_name="run_shell_command",
                    tool_input={"command": "npm run verify"},
                    error_text=f"Exit Code: 1 (cycle {idx + 1})",
                    ledger_dir=ldir,
                )

            tripped = guard_hook.check_pre_tool_use(
                {
                    "session_id": sid,
                    "transcript_path": str(transcript),
                    "tool_name": "edit",
                    "tool_input": {"file_path": str(ROOT / "src/main/default/classes/OrderService.cls")},
                },
                root=ROOT,
                ledger_dir=ldir,
                branch="task/20990101000001",
            )
            self.assertIsNotNone(tripped)
            self.assertIs(tripped.get("continue"), False)
            self.assertNotIn("decision", tripped)
            self.assertIn("CIRCUIT_BREAKER", tripped["stopReason"])

            # Out-of-repo writes ONLY under Qwen project AutoMemory (~/.qwen/projects/<slug>/memory/*.md) must NOT be blocked.
            outside_memory_path = Path(tmp) / ".qwen" / "projects" / "crm-pkg-qwen" / "memory" / "pitfall.md"
            with patch.object(Path, "home", return_value=Path(tmp)):
                self.assertIsNone(
                    guard_hook.check_pre_tool_use(
                        {
                            "session_id": sid,
                            "transcript_path": str(transcript),
                            "tool_name": "write_file",
                            "tool_input": {"file_path": str(outside_memory_path)},
                        },
                        root=ROOT,
                        ledger_dir=ldir,
                        branch="task/20990101000001",
                    )
                )

            # Still tripped within the same user turn (no new user message yet)
            still_tripped = guard_hook.check_pre_tool_use(
                {
                    "session_id": sid,
                    "transcript_path": str(transcript),
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run verify"},
                },
                root=ROOT,
                ledger_dir=ldir,
            )
            self.assertIsNotNone(still_tripped)
            self.assertIs(still_tripped.get("continue"), False)

            # User sends a new resume turn: generic circuit-breaker state resets, but the task session stays closed.
            with transcript.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "user", "message": {"parts": [{"text": "continue"}]}}) + "\n")
            resumed_payload = {
                "session_id": sid,
                "transcript_path": str(transcript),
                "tool_name": "run_shell_command",
                "tool_input": {"command": "npm run verify"},
            }
            self.assertIsNone(
                guard_hook.check_pre_tool_use(
                    resumed_payload, root=ROOT, ledger_dir=ldir, branch="master"
                )
            )
            closed_task_session = guard_hook.check_pre_tool_use(
                resumed_payload, root=ROOT, ledger_dir=ldir, branch="task/20990101000001"
            )
            self.assertIsNotNone(closed_task_session)
            self.assertIn("UNFINISHED_RUN_SESSION_CLOSED", closed_task_session["stopReason"])

            # A fresh stagnant loop (6 unedited shell failures after unlock) trips again cleanly
            for _ in range(6):
                tl.append_entry(
                    session_id=sid,
                    event_name="PostToolUseFailure",
                    tool_name="run_shell_command",
                    tool_input={"command": "npm run verify"},
                    error_text="Exit Code: 1",
                    ledger_dir=ldir,
                )
            re_tripped = guard_hook.check_pre_tool_use(
                {
                    "session_id": sid,
                    "transcript_path": str(transcript),
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run verify"},
                },
                root=ROOT,
                ledger_dir=ldir,
            )
            self.assertIsNotNone(re_tripped)
            self.assertIs(re_tripped.get("continue"), False)
            self.assertIn("CIRCUIT_BREAKER", re_tripped["stopReason"])



class TaskCliEndToEndTests(unittest.TestCase):
    def _init_repo(self, repo: Path) -> None:
        (repo / "tasks" / "todo").mkdir(parents=True)
        (repo / "tasks" / "active").mkdir(parents=True)
        (repo / "tasks" / "done").mkdir(parents=True)
        (repo / "docs").mkdir(parents=True)
        (repo / "ops").mkdir(parents=True)
        (repo / "src" / "main" / "default" / "classes").mkdir(parents=True)

        (repo / ".gitignore").write_text(
            "/.qwen-home/\n/.qwen/\n/.supervisor/\n/.sfdx/\n/.sf/\n.env\n",
            encoding="utf-8",
        )
        t1_name = "20261203000001-bugfix-20261129053500-demo-fix.md"
        t2_name = "20261203000002-feature-20261129053500-downstream.md"
        (repo / "tasks" / "todo" / t1_name).write_text(
            "# 20261203000001 — Demo Fix\n\n"
            "- type: bugfix\n"
            "- depends_on: []\n"
            "- state: READY\n"
            "- review: NOT_REQUESTED\n"
            "- role: developer\n"
            "- allowed_test_edits: [src/main/default/classes/DemoTest.cls]\n\n"
            "## Scope\nFix demo class.\n",
            encoding="utf-8",
        )
        (repo / "tasks" / "todo" / t2_name).write_text(
            "# 20261203000002 — Downstream Feature\n\n"
            "- type: feature\n"
            "- depends_on: [20261203000001]\n"
            "- state: BLOCKED\n"
            "- review: NOT_REQUESTED\n"
            "- role: developer\n\n"
            "## Scope\nWait for demo fix.\n",
            encoding="utf-8",
        )
        (repo / "tasks" / "ROOT.md").write_text(
            "# Root\n\n"
            f"- [20261203000001 — Demo Fix](todo/{t1_name}): **`READY`**\n"
            f"- [20261203000002 — Downstream](todo/{t2_name}): `BLOCKED` (depends_on `20261203000001`)\n",
            encoding="utf-8",
        )
        (repo / "ops" / "KANBAN.md").write_text(
            "# Training Kanban\n\n"
            "| ID | Parent | Depends On | State | Review | Task |\n"
            "|---|---|---|---|---|---|\n"
            f"| 20261203000001 | 20261129053500 | None | READY | NOT_REQUESTED | tasks/todo/{t1_name} |\n"
            f"| 20261203000002 | 20261129053500 | 20261203000001 | BLOCKED | NOT_REQUESTED | tasks/todo/{t2_name} |\n",
            encoding="utf-8",
        )
        (repo / "ops" / "STATUS.md").write_text(
            "# Work Status\n\n"
            "- updated_at: 2026-12-03T00:00:00+01:00\n"
            "- state: READY\n"
            f"- current_task: [`20261203000001`](../tasks/todo/{t1_name})\n",
            encoding="utf-8",
        )
        # Historical milestone review referencing tasks/todo/ should remain untouched & valid
        (repo / "docs" / "milestone-review-20261202.md").write_text(
            f"# Review\nSee [demo](../tasks/todo/{t1_name}).\n",
            encoding="utf-8",
        )
        (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
            "public with sharing class Demo {}\n",
            encoding="utf-8",
        )

        def _git(*args: str) -> None:
            res = subprocess.run(
                ["git", *args],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"git {args} failed: {res.stdout}\n{res.stderr}")

        _git("init", "-b", "master")
        _git("config", "user.name", "Test")
        _git("config", "user.email", "test@local")
        _git("add", "-A")
        _git("commit", "-m", "initial baseline")

    def _create_subtask(self, repo: Path, parent: str, title: str, artifact: str) -> int:
        return task_cli.main([
            "--repo-root", str(repo),
            "subtask-create", parent,
            "--type", "improvement",
            "--title", title,
            "--objective", f"Complete {title}.",
            "--artifact", artifact,
            "--scope", f"Update {artifact.split('#', 1)[1]} in the named artifact.",
            "--acceptance", f"The {title} behavior is covered by a concrete check.",
            "--estimated-total-lines", "12",
        ])

    def _create_recovery_planner(self, repo: Path, root_id: str) -> str:
        ledger_dir = repo / ".supervisor" / "ledger"
        task_cli.trt.record_unfinished_run(
            task_id=root_id,
            branch=f"task/{root_id}",
            session_id="first-session",
            reason="compaction_halt",
            run_key="first-session",
            root=repo,
            ledger_dir=ledger_dir,
        )
        self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 0)
        return f"{root_id}-01"

    def _guard_edit(self, repo: Path, root_id: str, path: str = "src/main/default/classes/Demo.cls") -> dict | None:
        return guard_hook.check_pre_tool_use(
            {"tool_name": "edit", "tool_input": {"file_path": str(repo / path)}},
            root=repo,
            branch=f"task/{root_id}",
            ledger_dir=repo / ".supervisor" / "ledger",
        )

    def _guard_shell(self, repo: Path, root_id: str, command: str) -> dict | None:
        return guard_hook.check_pre_tool_use(
            {"tool_name": "run_shell_command", "tool_input": {"command": command}},
            root=repo,
            branch=f"task/{root_id}",
            ledger_dir=repo / ".supervisor" / "ledger",
        )

    def test_guard_requires_recovery_planner_and_selected_work_leaf_before_edits(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            planner_id = f"{root_id}-01"
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
                self.assertEqual(self._create_recovery_planner(repo, root_id), planner_id)

                blocked = self._guard_edit(repo, root_id)
                self.assertIsNotNone(blocked)
                self.assertEqual(blocked["decision"], "block")
                self.assertIn("PLANNING_ONLY", blocked["reason"])

                for command in (
                    "npm run task:subtask-plan",
                    "npm run task:subtask-next",
                    "npm run test:task-cli",
                    "npm run verify",
                    "git diff --stat",
                    "rg -n Scope tasks/active",
                    "Get-Content tasks/active",
                ):
                    self.assertIsNone(self._guard_shell(repo, root_id, command), command)

                for command in (
                    "npm run task:subtask-create -- 20261203000001 --type improvement",
                    "npm run task:submit -- 20261203000001 --summary premature",
                    "powershell -Command Set-Content src/main/default/classes/Demo.cls x",
                    "npm run task:subtask-next && Set-Content src/main/default/classes/Demo.cls x",
                ):
                    blocked_shell = self._guard_shell(repo, root_id, command)
                    self.assertIsNotNone(blocked_shell, command)
                    self.assertEqual(blocked_shell["decision"], "block")
                    if "task:submit" in command:
                        self.assertIn("Do not submit the root or switch to another task", blocked_shell["reason"])
                        self.assertIn("process every work child sequentially", blocked_shell["reason"])
                        self.assertIn("task:subtask-done", blocked_shell["reason"])

                blocked_mcp = guard_hook.check_pre_tool_use(
                    {"tool_name": "mcp__nimbus__query_graph", "tool_input": {"query": "SELECT Id FROM Account"}},
                    root=repo,
                    branch=f"task/{root_id}",
                    ledger_dir=repo / ".supervisor" / "ledger",
                )
                self.assertIsNotNone(blocked_mcp)
                self.assertIn("MCP calls are unavailable", blocked_mcp["reason"])

                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                still_planning = self._guard_edit(repo, root_id)
                self.assertIsNotNone(still_planning)
                self.assertIn("PLANNING_ONLY", still_planning["reason"])

                plan = {
                    "steps": [
                        {"id": "S1", "title": "Update service", "artifact": "src/main/default/classes/Demo.cls#Demo.update"},
                        {"id": "S2", "title": "Add behavior test", "artifact": "src/main/default/classes/DemoTest.cls#DemoTest.testUpdate"},
                    ],
                    "subtasks": [
                        {"title": "Update Demo service", "description": "Implement the selected service behavior.", "step_ids": ["S1"], "acceptance": ["The service behavior is validated."], "estimated_total_lines": 20},
                        {"title": "Test Demo update", "description": "Add focused coverage for the service behavior.", "step_ids": ["S2"], "acceptance": ["The test asserts the changed behavior."], "estimated_total_lines": 18},
                    ],
                }
                self.assertEqual(task_cli.main([
                    "--repo-root", str(repo), "subtask-create-batch", "--plan-json",
                    json.dumps(plan, separators=(",", ":")),
                ]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-done", planner_id]), 0)

                selection_required = self._guard_edit(repo, root_id)
                self.assertIsNotNone(selection_required)
                self.assertIn("SUBTASK_SELECTION_REQUIRED", selection_required["reason"])
                self.assertIsNone(self._guard_shell(repo, root_id, "npm run task:subtask-next"))
                blocked_extension = self._guard_shell(
                    repo,
                    root_id,
                    "npm run task:subtask-create -- 20261203000001 --type improvement --title Extra --objective Scope "
                    "--artifact src/main/default/classes/Demo.cls#Demo.extra --scope Update --acceptance Covered "
                    "--estimated-total-lines 10",
                )
                self.assertIsNotNone(blocked_extension)
                self.assertIn("RECOVERY_BATCH_PENDING", blocked_extension["reason"])
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertIsNone(self._guard_edit(repo, root_id))

    def test_guard_allows_root_edits_after_auditable_no_split(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
                planner_id = self._create_recovery_planner(repo, root_id)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertEqual(task_cli.main([
                    "--repo-root", str(repo), "subtask-done", planner_id,
                    "--summary", "NO_SPLIT_REQUIRED: the remaining change is one indivisible service update.",
                ]), 0)
            self.assertIsNone(self._guard_edit(repo, root_id))

    def test_guard_requires_task_subtask_next_for_ready_work_child(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
                self.assertEqual(
                    self._create_subtask(repo, root_id, "First unit", "src/main/default/classes/Demo.cls#Demo.update"),
                    0,
                )
                blocked = self._guard_edit(repo, root_id)
                self.assertIsNotNone(blocked)
                self.assertIn("SUBTASK_SELECTION_REQUIRED", blocked["reason"])
                self.assertIsNone(self._guard_shell(
                    repo,
                    root_id,
                    "npm run task:subtask-create -- 20261203000001 --type improvement --title Second --objective Scope "
                    "--artifact src/main/default/classes/Demo.cls#Demo.second --scope Update --acceptance Covered "
                    "--estimated-total-lines 10",
                ))
                self.assertEqual(
                    self._create_subtask(repo, root_id, "Second unit", "src/main/default/classes/Demo.cls#Demo.second"),
                    0,
                )
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
            self.assertIsNone(self._guard_edit(repo, root_id))

    def test_guard_fails_closed_on_interrupted_child_move_until_cli_reconciles(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
                self.assertEqual(
                    self._create_subtask(repo, root_id, "Interrupted unit", "src/main/default/classes/Demo.cls#Demo.update"),
                    0,
                )
                child_name = f"{root_id}-01-improvement-{root_id}-interrupted-unit.md"
                todo_path = repo / "tasks" / "todo" / child_name
                active_path = repo / "tasks" / "active" / child_name
                header, body = task_cli.split_header_body(todo_path.read_text(encoding="utf-8"))
                active_text = task_cli.set_header_line(header, "state", "IN_PROGRESS")
                active_text = task_cli.set_header_line(active_text, "branch", f"task/{root_id}") + body
                active_path.write_text(active_text, encoding="utf-8")

                blocked = self._guard_edit(repo, root_id)
                self.assertIsNotNone(blocked)
                self.assertIn("SUBTASK_STATE_CONFLICT", blocked["reason"])
                self.assertIsNone(self._guard_shell(repo, root_id, "git diff --stat"))
                self.assertIsNone(self._guard_shell(repo, root_id, "npm run task:subtask-next"))

                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertFalse(todo_path.exists())
            self.assertIsNone(self._guard_edit(repo, root_id))

    def test_unfinished_run_creates_one_planner_and_batch_recovers_partial_writes(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            root_name = f"{root_id}-bugfix-20261129053500-demo-fix.md"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            ledger_dir = repo / ".supervisor" / "ledger"
            task_cli.trt.record_unfinished_run(
                task_id=root_id, branch=f"task/{root_id}", session_id="first-session",
                reason="circuit_breaker", run_key="first-session", root=repo, ledger_dir=ledger_dir,
            )

            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                root_path = repo / "tasks" / "active" / root_name
                parent_before = root_path.read_bytes()
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 0)
                planner_name = f"{root_id}-01-bugfix-{root_id}-plan-remaining-work.md"
                planner_path = repo / "tasks" / "todo" / planner_name
                self.assertTrue(planner_path.exists())
                self.assertIn("- subtask_kind: planning", planner_path.read_text(encoding="utf-8"))
                self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 2)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)

                plan = {
                    "steps": [
                        {"id": "S1", "title": "Update service behavior", "artifact": "src/main/default/classes/Demo.cls#Demo.update"},
                        {"id": "S2", "title": "Add focused test coverage", "artifact": "src/main/default/classes/DemoTest.cls#DemoTest.testUpdate"},
                    ],
                    "subtasks": [
                        {"title": "Update Demo service", "description": "Implement the service behavior for the selected request.", "step_ids": ["S1"], "acceptance": ["The service behavior is covered by a deterministic check."], "estimated_total_lines": 20},
                        {"title": "Cover Demo update behavior", "description": "Add focused tests for the changed service behavior.", "step_ids": ["S2"], "acceptance": ["The new test covers the changed behavior and passes."], "estimated_total_lines": 18},
                    ],
                }
                command = ["--repo-root", str(repo), "subtask-create-batch", "--plan-json", json.dumps(plan, separators=(",", ":"))]
                invalid_plans = []
                overlapping = json.loads(json.dumps(plan))
                overlapping["subtasks"][1]["step_ids"] = ["S1"]
                invalid_plans.append(overlapping)
                duplicate_titles = json.loads(json.dumps(plan))
                duplicate_titles["subtasks"][1]["title"] = duplicate_titles["subtasks"][0]["title"]
                invalid_plans.append(duplicate_titles)
                unknown_step = json.loads(json.dumps(plan))
                unknown_step["subtasks"][1]["step_ids"] = ["S3"]
                invalid_plans.append(unknown_step)
                invalid_artifact = json.loads(json.dumps(plan))
                invalid_artifact["steps"][0]["artifact"] = "../outside/Source.cls#Method"
                invalid_plans.append(invalid_artifact)
                invalid_type = json.loads(json.dumps(plan))
                invalid_type["steps"][0]["title"] = 42
                invalid_plans.append(invalid_type)
                for invalid_plan in invalid_plans:
                    error = io.StringIO()
                    with contextlib.redirect_stderr(error):
                        self.assertEqual(task_cli.main([
                            "--repo-root", str(repo), "subtask-create-batch", "--plan-json", json.dumps(invalid_plan),
                        ]), 1)
                    self.assertTrue(
                        "INVALID_SUBTASK_BATCH" in error.getvalue() or "Invalid --artifact" in error.getvalue(),
                        error.getvalue(),
                    )
                    self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 2)
                self.assertFalse(any("update-demo-service" in path.name for path in (repo / "tasks" / "todo").glob("*.md")))

                original_write = task_cli.atomic_write_text
                writes = {"count": 0}

                def interrupt_second_write(path: Path, text: str) -> None:
                    writes["count"] += 1
                    if writes["count"] == 2:
                        raise OSError("simulated stop after first batch child")
                    original_write(path, text)

                with patch.object(task_cli, "atomic_write_text", side_effect=interrupt_second_write), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(task_cli.main(command), 1)
                self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 3)
                self.assertEqual(task_cli.main(command), 0)
                self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 4)
                self.assertEqual(task_cli.main(command), 0)
                self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 4)
                alternate_plan = json.loads(json.dumps(plan))
                alternate_plan["subtasks"][0]["description"] = "A different plan must not add another batch."
                conflict = io.StringIO()
                with contextlib.redirect_stderr(conflict):
                    self.assertEqual(task_cli.main([
                        "--repo-root", str(repo), "subtask-create-batch", "--plan-json", json.dumps(alternate_plan),
                    ]), 1)
                self.assertIn("SUBTASK_BATCH_ALREADY_CREATED", conflict.getvalue())
                split_summary = io.StringIO()
                with contextlib.redirect_stderr(split_summary):
                    self.assertEqual(task_cli.main([
                        "--repo-root", str(repo), "subtask-done", f"{root_id}-01",
                        "--summary", "NO_SPLIT_REQUIRED: despite batch",
                    ]), 1)
                self.assertIn("SUBTASK_SPLIT_ALREADY_CREATED", split_summary.getvalue())
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-done", f"{root_id}-01"]), 0)

                first_work = repo / "tasks" / "todo" / f"{root_id}-02-bugfix-{root_id}-update-demo-service.md"
                first_text = first_work.read_text(encoding="utf-8")
                self.assertIn(f"Parent: `{root_id}`", first_text)
                self.assertIn("- Cover Demo update behavior", first_text)
                self.assertNotIn("Add focused tests for the changed service behavior.", first_text)
                self.assertIn("Implement the service behavior for the selected request.", first_text)
                self.assertEqual(root_path.read_bytes(), parent_before)

    def test_planner_no_split_summary_is_persisted(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            ledger_dir = repo / ".supervisor" / "ledger"
            task_cli.trt.record_unfinished_run(
                task_id=root_id, branch=f"task/{root_id}", session_id="first-session",
                reason="compaction_halt", run_key="first-session", root=repo, ledger_dir=ledger_dir,
            )
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                missing_outcome = io.StringIO()
                with contextlib.redirect_stderr(missing_outcome):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-done", f"{root_id}-01"]), 1)
                self.assertIn("PLANNING_CHILD_OUTCOME_REQUIRED", missing_outcome.getvalue())
                self.assertEqual(task_cli.main([
                    "--repo-root", str(repo), "subtask-done", f"{root_id}-01",
                    "--summary", "NO_SPLIT_REQUIRED: the remaining change is one indivisible service update.",
                ]), 0)
            planner = repo / "tasks" / "active" / f"{root_id}-01-bugfix-{root_id}-plan-remaining-work.md"
            planner_text = planner.read_text(encoding="utf-8")
            self.assertIn("- state: SUBTASK_DONE", planner_text)
            self.assertIn("NO_SPLIT_REQUIRED: the remaining change is one indivisible service update.", planner_text)

    def test_subtask_next_reconciles_missing_planner_and_existing_open_child_blocks_duplicate(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            ledger_dir = repo / ".supervisor" / "ledger"
            task_cli.trt.record_unfinished_run(
                task_id=root_id, branch=f"task/{root_id}", session_id="first-session",
                reason="circuit_breaker", run_key="first-session", root=repo, ledger_dir=ledger_dir,
            )
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
            planner = repo / "tasks" / "active" / f"{root_id}-01-bugfix-{root_id}-plan-remaining-work.md"
            self.assertTrue(planner.exists())
            self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 2)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            ledger_dir = repo / ".supervisor" / "ledger"
            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                self._create_subtask(repo, root_id, "Existing open work", "src/main/default/classes/Demo.cls#Demo.existing")
                task_cli.trt.record_unfinished_run(
                    task_id=root_id, branch=f"task/{root_id}", session_id="first-session",
                    reason="circuit_breaker", run_key="first-session", root=repo, ledger_dir=ledger_dir,
                )
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 0)
                self.assertIn(f"OPEN_SUBTASK_EXISTS:{root_id}-01", output.getvalue())
                self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 2)

    def test_subtask_planner_capacity_reserves_two_work_records_and_locks_for_reviewer(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                for sequence in range(1, 18):
                    task_id = f"{root_id}-{sequence:02d}"
                    text = task_cli._render_subtask_file(
                        task_id=task_id, parent_id=root_id, role="developer", task_type="improvement",
                        title=f"Completed {sequence}", objective="Already completed task.",
                        artifacts=["src/main/default/classes/Demo.cls#Demo.method"], scopes=["completed scope"],
                        criteria=["Completed acceptance."], estimated_total_lines=5,
                        creation_key=f"{sequence:064x}", subtask_kind="planned",
                    )
                    header, body = task_cli.split_header_body(text)
                    text = task_cli.set_header_line(header, "state", "SUBTASK_DONE") + body
                    (repo / "tasks" / "done" / f"{task_id}-improvement-{root_id}-completed-{sequence}.md").write_text(text, encoding="utf-8")

                ledger_dir = repo / ".supervisor" / "ledger"
                task_cli.trt.record_unfinished_run(
                    task_id=root_id, branch=f"task/{root_id}", session_id="first-session",
                    reason="compaction_halt", run_key="first-session", root=repo, ledger_dir=ledger_dir,
                )
                error = io.StringIO()
                with contextlib.redirect_stderr(error):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 1)
            self.assertIn("SUBTASK_PLAN_CAPACITY_ERROR", error.getvalue())
            self.assertTrue(task_cli.trt.is_task_auto_blocked(root_id, ledger_dir=ledger_dir))
            self.assertEqual(task_cli.trt.get_task_run_state(root_id, ledger_dir=ledger_dir).get("escalation_reason"), "SUBTASK_PLAN_CAPACITY_ERROR")
            self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 18)

    def test_subtask_recovery_uses_exact_last_three_family_slots(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                for sequence in range(1, 17):
                    task_id = f"{root_id}-{sequence:02d}"
                    text = task_cli._render_subtask_file(
                        task_id=task_id, parent_id=root_id, role="developer", task_type="improvement",
                        title=f"Completed {sequence}", objective="Already completed task.",
                        artifacts=["src/main/default/classes/Demo.cls#Demo.method"], scopes=["completed scope"],
                        criteria=["Completed acceptance."], estimated_total_lines=5,
                        creation_key=f"{sequence:064x}", subtask_kind="planned",
                    )
                    header, body = task_cli.split_header_body(text)
                    completed = task_cli.set_header_line(header, "state", "SUBTASK_DONE") + body
                    (repo / "tasks" / "done" / f"{task_id}-improvement-{root_id}-completed-{sequence}.md").write_text(completed, encoding="utf-8")

                ledger_dir = repo / ".supervisor" / "ledger"
                task_cli.trt.record_unfinished_run(
                    task_id=root_id, branch=f"task/{root_id}", session_id="first-session",
                    reason="circuit_breaker", run_key="first-session", root=repo, ledger_dir=ledger_dir,
                )
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                payload = {
                    "steps": [
                        {"id": "S1", "title": "Update method", "artifact": "src/main/default/classes/Demo.cls#Demo.update"},
                        {"id": "S2", "title": "Add test", "artifact": "src/main/default/classes/DemoTest.cls#DemoTest.testUpdate"},
                    ],
                    "subtasks": [
                        {"title": "Implement method", "description": "Implement the method behavior.", "step_ids": ["S1"], "acceptance": ["Method behavior is validated."], "estimated_total_lines": 10},
                        {"title": "Test method", "description": "Add a focused behavior test.", "step_ids": ["S2"], "acceptance": ["The test covers the changed behavior."], "estimated_total_lines": 8},
                    ],
                }
                self.assertEqual(task_cli.main([
                    "--repo-root", str(repo), "subtask-create-batch", "--plan-json", json.dumps(payload, separators=(",", ":")),
                ]), 0)
            self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 20)
            self.assertFalse(task_cli.trt.is_task_auto_blocked(root_id, ledger_dir=ledger_dir))

    def test_first_unfinished_halt_invokes_planner_recovery_once(self) -> None:
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            copied_scripts = repo / "scripts"
            copied_scripts.mkdir()
            for name in ("harness_config.py", "task-cli.py", "task_run_tracker.py", "tool_ledger.py"):
                shutil.copy2(SCRIPTS_DIR / name, copied_scripts / name)
            ledger_dir = repo / ".supervisor" / "ledger"
            result = guard_hook._record_halt_and_maybe_auto_block(
                {"continue": False, "stopReason": "CIRCUIT_BREAKER"},
                halt_kind="circuit_breaker", session_id="halt-session", transcript_path=None,
                root=repo, ledger_dir=ledger_dir, active_branch=f"task/{root_id}",
            )
            self.assertIn("PLANNING_CHILD_CREATED", result["stopReason"])
            planner = repo / "tasks" / "todo" / f"{root_id}-01-bugfix-{root_id}-plan-remaining-work.md"
            self.assertTrue(planner.exists())
            self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 2)
            repeated = guard_hook._record_halt_and_maybe_auto_block(
                {"continue": False, "stopReason": "CIRCUIT_BREAKER"},
                halt_kind="circuit_breaker", session_id="halt-session", transcript_path=None,
                root=repo, ledger_dir=ledger_dir, active_branch=f"task/{root_id}",
            )
            self.assertIn("PLANNING_CHILD_EXISTS", repeated["stopReason"])
            self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 2)
            second = guard_hook._record_halt_and_maybe_auto_block(
                {"continue": False, "stopReason": "CIRCUIT_BREAKER"},
                halt_kind="circuit_breaker", session_id="second-session", transcript_path=None,
                root=repo, ledger_dir=ledger_dir, active_branch=f"task/{root_id}",
            )
            self.assertIn("REPEATED_UNFINISHED_RUNS", second["stopReason"])
            self.assertEqual(len(task_cli.task_family_files(repo, root_id)), 2)

    def test_child_task_resume_split_submit_and_accept(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            root_name = f"{root_id}-bugfix-20261129053500-demo-fix.md"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                root_before = (repo / "tasks" / "active" / root_name).read_bytes()
                self.assertEqual(
                    self._create_subtask(repo, root_id, "First unit", "src/main/default/classes/Demo.cls#Demo.first"),
                    0,
                )
                self.assertEqual(
                    self._create_subtask(repo, root_id, "Second unit", "src/main/default/classes/Demo.cls#Demo.second"),
                    0,
                )
                self.assertEqual((repo / "tasks" / "active" / root_name).read_bytes(), root_before)

                first_child_todo = repo / "tasks" / "todo" / f"{root_id}-01-improvement-{root_id}-first-unit.md"
                original_unlink = Path.unlink
                failed_move = {"done": False}

                def interrupt_child_move(path: Path, *args, **kwargs):
                    if path == first_child_todo and not failed_move["done"]:
                        failed_move["done"] = True
                        raise OSError("simulated session stop after destination write")
                    return original_unlink(path, *args, **kwargs)

                with patch.object(Path, "unlink", new=interrupt_child_move), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 1)
                self.assertTrue(first_child_todo.exists())
                self.assertTrue((repo / "tasks" / "active" / first_child_todo.name).exists())
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                # A fresh session resumes the same IN_PROGRESS leaf.
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertIn(f"[SUBTASK {root_id}-01]", buf.getvalue())
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-done", f"{root_id}-01"]), 0)

                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertEqual(
                    self._create_subtask(
                        repo, f"{root_id}-02", "Nested unit", "src/main/default/classes/Demo.cls#Demo.nested"
                    ),
                    0,
                )
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-done", f"{root_id}-03"]), 0)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertIn("ALL_SUBTASKS_DONE", buf.getvalue())
                self.assertEqual((repo / "tasks" / "active" / root_name).read_bytes(), root_before)

                self.assertEqual(
                    self._create_subtask(repo, root_id, "Open unit", "src/main/default/classes/Demo.cls#Demo.open"),
                    0,
                )
                submit_args = [
                    "--repo-root", str(repo), "submit", root_id,
                    "--summary", "Child task lifecycle test",
                    "--sources", "none",
                    "--traceability", "Scope#1 :: Demo.method :: DemoTest.testMethod (asserts state)",
                    "--skip-verify",
                ]
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(task_cli.main(submit_args), 1)
                self.assertIn("OPEN_SUBTASKS", err.getvalue())
                self.assertIn("task:subtask-next", err.getvalue())
                self.assertIn("task:subtask-done", err.getvalue())
                self.assertIn("Submit the root only when no open descendants remain", err.getvalue())
                self.assertIn("- state: IN_PROGRESS", (repo / "tasks" / "active" / root_name).read_text(encoding="utf-8"))

                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-done", f"{root_id}-04"]), 0)
                self.assertEqual(task_cli.main(submit_args), 0)

            branch_child = subprocess.check_output(
                ["git", "show", f"task/{root_id}:tasks/active/{root_id}-03-improvement-{root_id}-02-nested-unit.md"],
                cwd=str(repo), text=True, encoding="utf-8",
            )
            self.assertIn("- state: PENDING_CHANGE", branch_child)
            self.assertIn("- sources_used: none", branch_child)
            original_git = task_cli.git
            interrupted = {"done": False}

            def fail_accept_commit(git_root: Path, *args: str, **kwargs):
                if args and args[0] == "commit" and any(
                    str(value).startswith(f"task({root_id})[ops]: close") for value in args
                ) and not interrupted["done"]:
                    interrupted["done"] = True
                    raise RuntimeError("simulated interruption before accept commit")
                return original_git(git_root, *args, **kwargs)

            accept_args = ["--repo-root", str(repo), "accept", root_id, "--review", "ACCEPTED"]
            with patch.object(task_cli, "git", side_effect=fail_accept_commit), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(task_cli.main(accept_args), 1)
            self.assertEqual(task_cli.main(accept_args), 0)
            done_nested = repo / "tasks" / "done" / f"{root_id}-03-improvement-{root_id}-02-nested-unit.md"
            self.assertIn("- state: DONE", done_nested.read_text(encoding="utf-8"))
            self.assertEqual(val_mod.check_tasks(root=repo, is_task_branch=False), [])

    def test_subtask_create_rejects_wrong_branch_and_terminal_parent_without_writes(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            todo_dir = repo / "tasks" / "todo"
            original_records = sorted(path.name for path in todo_dir.glob("*.md"))
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(
                    self._create_subtask(repo, root_id, "Wrong branch", "src/main/default/classes/Demo.cls#Demo.wrong"),
                    1,
                )
            self.assertEqual(sorted(path.name for path in todo_dir.glob("*.md")), original_records)

            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(
                        self._create_subtask(
                            repo, "20261203000002", "Invalid parent", "src/main/default/classes/Demo.cls#Demo.invalid"
                        ),
                        1,
                    )
                self.assertEqual(
                    self._create_subtask(repo, root_id, "Terminal parent", "src/main/default/classes/Demo.cls#Demo.terminal"),
                    0,
                )
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-done", f"{root_id}-01"]), 0)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(
                        self._create_subtask(
                            repo, f"{root_id}-01", "Below terminal", "src/main/default/classes/Demo.cls#Demo.afterDone"
                        ),
                        1,
                    )
                self.assertIn("SUBTASK_PARENT_NOT_IN_PROGRESS", err.getvalue())
                self.assertEqual(len(list(todo_dir.glob(f"{root_id}-*.md"))), 0)
                self.assertEqual(len(list((repo / "tasks" / "active").glob(f"{root_id}-*.md"))), 2)

    def test_requeue_preserves_nested_children_and_restores_parent_state(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                self.assertEqual(
                    self._create_subtask(repo, root_id, "Container", "src/main/default/classes/Demo.cls#Demo.container"),
                    0,
                )
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                self.assertEqual(
                    self._create_subtask(
                        repo, f"{root_id}-01", "Nested child", "src/main/default/classes/Demo.cls#Demo.nested"
                    ),
                    0,
                )
                self.assertEqual(task_cli.main([
                    "--repo-root", str(repo), "block", root_id, "--blocker", "REPEATED_UNFINISHED_RUNS"
                ]), 0)
                self.assertEqual(task_cli.current_branch(repo), "master")
                original_git = task_cli.git
                interrupted = {"done": False}

                def fail_requeue_commit(git_root: Path, *args: str, **kwargs):
                    if args and args[0] == "commit" and any(
                        str(value).startswith(f"task({root_id})[ops]: requeue") for value in args
                    ) and not interrupted["done"]:
                        interrupted["done"] = True
                        raise RuntimeError("simulated interruption before requeue commit")
                    return original_git(git_root, *args, **kwargs)

                requeue_args = ["--repo-root", str(repo), "requeue", root_id, "--drop-branch"]
                with patch.object(task_cli, "git", side_effect=fail_requeue_commit), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(task_cli.main(requeue_args), 1)
                self.assertEqual(task_cli.main(requeue_args), 0)

            todo_dir = repo / "tasks" / "todo"
            container = todo_dir / f"{root_id}-01-improvement-{root_id}-container.md"
            nested = todo_dir / f"{root_id}-02-improvement-{root_id}-01-nested-child.md"
            self.assertIn("- state: READY", container.read_text(encoding="utf-8"))
            self.assertIn(f"- parent: {root_id}-01", nested.read_text(encoding="utf-8"))
            self.assertIn("- state: READY", nested.read_text(encoding="utf-8"))

            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            self.assertTrue((repo / "tasks" / "active" / container.name).exists())
            self.assertIn("- state: IN_PROGRESS", (repo / "tasks" / "active" / container.name).read_text(encoding="utf-8"))
            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
            self.assertTrue((repo / "tasks" / "active" / nested.name).exists())
            self.assertEqual(val_mod.check_tasks(root=repo, is_task_branch=True), [])

    def test_requeue_rejects_done_task_when_accept_cleanup_was_interrupted(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            subprocess.run(["git", "checkout", "master"], cwd=str(repo), check=True, capture_output=True, text=True)

            original_git = task_cli.git

            def interrupt_branch_delete(git_root: Path, *args: str, **kwargs):
                if args[:2] == ("branch", "-d"):
                    raise RuntimeError("simulated interruption after accepted task commit")
                return original_git(git_root, *args, **kwargs)

            accept_args = ["--repo-root", str(repo), "accept", root_id, "--review", "ACCEPTED"]
            with patch.object(task_cli, "git", side_effect=interrupt_branch_delete), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(task_cli.main(accept_args), 1)

            done_file = repo / "tasks" / "done" / f"{root_id}-bugfix-20261129053500-demo-fix.md"
            self.assertIn("- state: DONE", done_file.read_text(encoding="utf-8"))
            self.assertEqual(
                subprocess.run(["git", "rev-parse", "--verify", f"task/{root_id}"], cwd=str(repo), capture_output=True).returncode,
                0,
            )

            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "requeue", root_id]), 1)
            self.assertIn("not found in task queues", error.getvalue())
            self.assertIn("- state: DONE", done_file.read_text(encoding="utf-8"))

    def test_subtask_hard_limit_locks_root_and_records_planning_metrics(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            root_name = f"{root_id}-bugfix-20261129053500-demo-fix.md"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            with patch.object(task_cli, "DEFAULT_ROOT", repo):
                root_before = (repo / "tasks" / "active" / root_name).read_bytes()
                with contextlib.redirect_stdout(io.StringIO()):
                    for index in range(1, 20):
                        rc = self._create_subtask(
                            repo,
                            root_id,
                            f"Unit {index}",
                            f"src/main/default/classes/Demo.cls#Demo.unit{index}",
                        )
                        self.assertEqual(rc, 0)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc = self._create_subtask(
                        repo, root_id, "Unit 20", "src/main/default/classes/Demo.cls#Demo.unit20"
                    )
                self.assertEqual(rc, 1)
                self.assertIn("MAX_SUBTASK_COUNT_ERROR", err.getvalue())
                self.assertEqual((repo / "tasks" / "active" / root_name).read_bytes(), root_before)
                self.assertTrue(task_cli.trt.is_task_auto_blocked(root_id, ledger_dir=repo / ".supervisor" / "ledger"))
                metrics = task_cli.trt.load_blocked_task_metrics(ledger_dir=repo / ".supervisor" / "ledger")
                self.assertEqual(len(metrics), 1)
                self.assertEqual(metrics[0]["subtask_count"], 19)
                self.assertEqual(metrics[0]["subtask_open_count"], 19)
                status = io.StringIO()
                with contextlib.redirect_stdout(status):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "status"]), 0)
                self.assertIn("ACTIVE (0):", status.getvalue())
                self.assertIn("ESCALATED (1):", status.getvalue())
                self.assertIn("READY (0):", status.getvalue())
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 1)

    def test_full_claim_block_requeue_claim_submit_accept_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            t1 = "20261203000001"
            t2 = "20261203000002"
            t1_name = "20261203000001-bugfix-20261129053500-demo-fix.md"

            # 1. Claim on master -> atomically moves todo -> active on master, checks out task/<id>
            rc = task_cli.main(["--repo-root", str(repo), "claim", t1])
            self.assertEqual(rc, 0)
            self.assertEqual(task_cli.current_branch(repo), f"task/{t1}")
            self.assertTrue((repo / "tasks" / "active" / t1_name).exists())
            self.assertFalse((repo / "tasks" / "todo" / t1_name).exists())
            # Master itself sees IN_PROGRESS in ops/KANBAN.md and tasks/active/
            self.assertIn(f"| {t1} | 20261129053500 | None | IN_PROGRESS | NOT_REQUESTED | tasks/active/{t1_name} |", (repo / "ops" / "KANBAN.md").read_text(encoding="utf-8"))
            self.assertEqual(val_mod.check_links(val_mod.collect_markdown_files(repo), root=repo, is_task_branch=False), [])

            # 2. Simulate code edit + BLOCKED escalation -> commits WIP on task/<id> and returns to master
            (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                "public with sharing class Demo { public Boolean ok = true; }\n",
                encoding="utf-8",
            )
            rc = task_cli.main([
                "--repo-root", str(repo),
                "block", t1,
                "--blocker", "FROZEN_TEST_CONFLICT HttpTransportTest.cls:48",
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(task_cli.current_branch(repo), "master")
            self.assertEqual(task_cli.status_porcelain(repo), [])

            # 3. Reviewer requeues on master with --allow-test-edit + --drop-branch
            rc = task_cli.main([
                "--repo-root", str(repo),
                "requeue", t1,
                "--allow-test-edit", "src/main/default/classes/HttpTransportTest.cls",
                "--drop-branch",
            ])
            self.assertEqual(rc, 0)
            self.assertTrue((repo / "tasks" / "todo" / t1_name).exists())
            todo_txt = (repo / "tasks" / "todo" / t1_name).read_text(encoding="utf-8")
            self.assertIn("HttpTransportTest.cls", todo_txt)
            self.assertIn("- state: READY", todo_txt)

            # 4. Re-claim on master, implement code + doc, submit with ledger evidence
            rc = task_cli.main(["--repo-root", str(repo), "claim", t1])
            self.assertEqual(rc, 0)
            (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                "public with sharing class Demo { public Boolean fixed = true; }\n",
                encoding="utf-8",
            )
            (repo / "docs" / "api-lookup.md").write_text("# API Lookup\nUpdated.\n", encoding="utf-8")
            # Create a fake active session ledger entry to verify auto-inclusion
            ledger_dir = repo / ".supervisor" / "ledger"
            ledger_dir.mkdir(parents=True, exist_ok=True)
            (ledger_dir / "latest.json").write_text(json.dumps({"session_id": "sess-1", "ts": task_cli.now_iso()}), encoding="utf-8")
            (ledger_dir / "sess-1.jsonl").write_text(
                json.dumps({
                    "seq": 1,
                    "token": "EV-001-abcdef",
                    "ts": task_cli.now_iso(),
                    "session_id": "sess-1",
                    "category": "shell",
                    "tool_name": "run_shell_command",
                    "target": "npm run verify",
                    "status": "PASS",
                }) + "\n",
                encoding="utf-8",
            )
            rc = task_cli.main([
                "--repo-root", str(repo),
                "submit", t1,
                "--summary", "fix demo class",
                "--sources", "KB-APEX-002",
                "--traceability", "Scope#1 :: Demo.cls :: DemoTest.cls (asserts Demo.v == 2)",
                "--ledger-dir", str(ledger_dir),
                "--skip-verify",
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(task_cli.current_branch(repo), "master")
            self.assertEqual(task_cli.status_porcelain(repo), [])

            # 5. Reviewer accepts on master -> merges branch, moves active->done, unblocks downstream t2, deletes branch
            rc = task_cli.main(["--repo-root", str(repo), "accept", t1, "--review", "ACCEPTED"])
            self.assertEqual(rc, 0)
            self.assertTrue((repo / "tasks" / "done" / t1_name).exists())
            self.assertFalse((repo / "tasks" / "active" / t1_name).exists())
            done_txt = (repo / "tasks" / "done" / t1_name).read_text(encoding="utf-8")
            self.assertIn("- state: DONE", done_txt)
            self.assertIn("- review: ACCEPTED", done_txt)
            self.assertIn("EV-001-abcdef", done_txt)
            self.assertIn("### Requirement Traceability", done_txt)
            self.assertIn("| Scope#1 | Demo.cls | DemoTest.cls (asserts Demo.v == 2) |", done_txt)
            # Downstream task t2 automatically unblocked to READY!
            t2_txt = (repo / "tasks" / "todo" / "20261203000002-feature-20261129053500-downstream.md").read_text(encoding="utf-8")
            self.assertIn("- state: READY", t2_txt)
            # Validate full repo on master cleanly
            self.assertEqual(val_mod.check_tasks(root=repo, is_task_branch=False), [])
            self.assertEqual(val_mod.check_links(val_mod.collect_markdown_files(repo), root=repo, is_task_branch=False), [])

    def test_submit_stamps_verify_receipt_into_active_session_ledger_and_done_requires_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            t1 = "20261203000001"
            t1_name = "20261203000001-bugfix-20261129053500-demo-fix.md"

            rc = task_cli.main(["--repo-root", str(repo), "claim", t1])
            self.assertEqual(rc, 0)
            (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                "public with sharing class Demo { public Integer v = 2; }\n",
                encoding="utf-8",
            )

            # Active session exists with only an edit entry (NO prior `npm run verify` PASS yet)
            ledger_dir = repo / ".supervisor" / "ledger"
            ledger_dir.mkdir(parents=True)
            (ledger_dir / "latest.json").write_text(
                json.dumps({"session_id": "sess-live", "updated_at": task_cli.now_iso()}),
                encoding="utf-8",
            )
            (ledger_dir / "sess-live.jsonl").write_text(
                json.dumps({
                    "seq": 1,
                    "token": "EV-001-111111",
                    "ts": task_cli.now_iso(),
                    "session_id": "sess-live",
                    "category": "edit",
                    "tool_name": "edit",
                    "target": "src/main/default/classes/Demo.cls",
                    "status": "OK",
                }) + "\n",
                encoding="utf-8",
            )

            orig_run_cmd = task_cli.run_cmd

            def fake_run_cmd(cmd, *, cwd, check=True, env=None):
                if len(cmd) >= 3 and cmd[1] == "run" and cmd[2] == "verify":
                    return subprocess.CompletedProcess(cmd, 0, stdout="verify ok", stderr="")
                return orig_run_cmd(cmd, cwd=cwd, check=check, env=env)

            task_cli.run_cmd = fake_run_cmd
            try:
                rc = task_cli.main([
                    "--repo-root", str(repo),
                    "submit", t1,
                    "--summary", "update demo",
                    "--sources", "KB-APEX-001",
                    "--traceability", "Scope#1 :: Demo.cls :: DemoTest.cls (asserts v == 2)",
                    "--ledger-dir", str(ledger_dir),
                ])
            finally:
                task_cli.run_cmd = orig_run_cmd

            self.assertEqual(rc, 0)
            entries = [
                json.loads(line)
                for line in (ledger_dir / "sess-live.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            verify_entries = [
                e for e in entries
                if e.get("category") == "shell" and e.get("target") == "npm run verify" and e.get("status") == "PASS"
            ]
            self.assertEqual(len(verify_entries), 1, f"Expected cmd_submit to stamp npm run verify PASS: {entries}")
            verify_tok = verify_entries[0]["token"]

            # Verify the Completion Record on task/<id> cites the freshly stamped verify token
            task_on_branch = subprocess.check_output(
                ["git", "show", f"task/{t1}:tasks/active/{t1_name}"],
                cwd=str(repo),
                text=True,
                encoding="utf-8",
            )
            self.assertIn(verify_tok, task_on_branch)

            # Verify validate-workbench rejects DONE with review: NOT_REQUESTED
            done_bad = repo / "tasks" / "done" / "20261203000099-feature-20261129053500-bad-done.md"
            done_bad.write_text(
                "# Bad\n\n- type: feature\n- state: DONE\n- review: NOT_REQUESTED\n",
                encoding="utf-8",
            )
            errs = val_mod.check_tasks(root=repo, is_task_branch=False)
            self.assertTrue(any("INVALID_DONE_REVIEW" in e for e in errs), f"Expected INVALID_DONE_REVIEW, got {errs}")

    def test_status_shows_branch_state_and_requeue_archives_branch_without_drop(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            t1 = "20261203000001"

            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", t1]), 0)
            self.assertEqual(
                task_cli.main([
                    "--repo-root", str(repo),
                    "block", t1,
                    "--blocker", "FROZEN_TEST_CONFLICT DemoTest.cls:12",
                ]),
                0,
            )
            self.assertEqual(task_cli.current_branch(repo), "master")

            # On master, `task:status` must show both master IN_PROGRESS and branch BLOCKED + reason
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = task_cli.main(["--repo-root", str(repo), "status"])
            self.assertEqual(rc, 0)
            status_out = buf.getvalue()
            self.assertIn("master: IN_PROGRESS | branch: BLOCKED", status_out)
            self.assertIn("FROZEN_TEST_CONFLICT DemoTest.cls:12", status_out)

            # Requeue WITHOUT --drop-branch must archive task/<id> -> archive/task-<id>-*
            # so a subsequent `task:claim` succeeds without colliding on existing branch
            rc = task_cli.main(["--repo-root", str(repo), "requeue", t1])
            self.assertEqual(rc, 0)
            branches = subprocess.check_output(
                ["git", "branch", "--list"],
                cwd=str(repo),
                text=True,
                encoding="utf-8",
            )
            self.assertNotIn(f"task/{t1}", branches)
            self.assertIn(f"archive/task-{t1}-", branches)

            # Subsequent claim succeeds cleanly
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", t1]), 0)
            self.assertEqual(task_cli.current_branch(repo), f"task/{t1}")

    def test_block_reverts_unauthorized_frozen_test_and_strips_completion_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            # Commit two test files: DemoTest.cls (authorized) and OtherFrozenTest.cls (NOT authorized)
            classes_dir = repo / "src" / "main" / "default" / "classes"
            (classes_dir / "DemoTest.cls").write_text("@IsTest private class DemoTest { /* v1 */ }\n", encoding="utf-8")
            (classes_dir / "OtherFrozenTest.cls").write_text("@IsTest private class OtherFrozenTest { /* v1 */ }\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add baseline tests"], cwd=str(repo), check=True, capture_output=True)

            t1 = "20261203000001"
            t1_name = "20261203000001-bugfix-20261129053500-demo-fix.md"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", t1]), 0)

            # Edit production code, authorized test, unauthorized frozen test, AND inject an aborted Completion Record
            (classes_dir / "Demo.cls").write_text("public with sharing class Demo { public Integer v = 2; }\n", encoding="utf-8")
            (classes_dir / "DemoTest.cls").write_text("@IsTest private class DemoTest { /* v2 */ }\n", encoding="utf-8")
            (classes_dir / "OtherFrozenTest.cls").write_text("@IsTest private class OtherFrozenTest { /* TAMPERED */ }\n", encoding="utf-8")
            active_task = repo / "tasks" / "active" / t1_name
            active_task.write_text(
                active_task.read_text(encoding="utf-8") + "\n## Completion Record\n\n- summary: aborted\n",
                encoding="utf-8",
            )

            rc = task_cli.main([
                "--repo-root", str(repo),
                "block", t1,
                "--blocker", "FROZEN_TEST_CONFLICT OtherFrozenTest.cls:1",
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(task_cli.current_branch(repo), "master")
            self.assertEqual(task_cli.status_porcelain(repo), [])

            # Inspect committed branch state: OtherFrozenTest.cls reverted to v1, Demo.cls & DemoTest.cls preserved, Completion Record stripped
            other_on_branch = subprocess.check_output(
                ["git", "show", f"task/{t1}:src/main/default/classes/OtherFrozenTest.cls"],
                cwd=str(repo), text=True, encoding="utf-8",
            )
            self.assertIn("/* v1 */", other_on_branch)
            self.assertNotIn("TAMPERED", other_on_branch)

            demo_on_branch = subprocess.check_output(
                ["git", "show", f"task/{t1}:src/main/default/classes/Demo.cls"],
                cwd=str(repo), text=True, encoding="utf-8",
            )
            self.assertIn("Integer v = 2", demo_on_branch)

            task_on_branch = subprocess.check_output(
                ["git", "show", f"task/{t1}:tasks/active/{t1_name}"],
                cwd=str(repo), text=True, encoding="utf-8",
            )
            self.assertIn("- state: BLOCKED", task_on_branch)
            self.assertNotIn("## Completion Record", task_on_branch)

    def test_submit_rolls_back_on_commit_failure_and_sanitizes_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            t1 = "20261203000001"
            t1_name = "20261203000001-bugfix-20261129053500-demo-fix.md"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", t1]), 0)

            (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                "public with sharing class Demo { public Boolean ok = true; }\n",
                encoding="utf-8",
            )
            ledger_dir = repo / ".supervisor" / "ledger"
            ledger_dir.mkdir(parents=True)
            (ledger_dir / "latest.json").write_text(
                json.dumps({"session_id": "sess-path", "updated_at": "2099-01-01T00:00:00Z"}),
                encoding="utf-8",
            )
            fake_user_root = "C:" + "\\Users\\" + "devuser\\work\\qwen"
            (ledger_dir / "sess-path.jsonl").write_text(
                json.dumps({
                    "seq": 1,
                    "token": "EV-001-123456",
                    "ts": "2099-01-01T00:00:00Z",
                    "session_id": "sess-path",
                    "category": "shell",
                    "tool_name": "run_shell_command",
                    "target": f"cd /d {repo} && npm run verify 2>&1",
                    "status": "PASS",
                }) + "\n" + json.dumps({
                    "seq": 2,
                    "token": "EV-002-654321",
                    "ts": "2099-01-01T00:00:00Z",
                    "session_id": "sess-path",
                    "category": "shell",
                    "tool_name": "run_shell_command",
                    "target": f"cd /d {fake_user_root} && npm test",
                    "status": "PASS",
                }) + "\n",
                encoding="utf-8",
            )

            # 1. Force a failing pre-commit hook (outside repo) to verify cmd_submit rolls back cleanly
            with tempfile.TemporaryDirectory() as hooks_tmp:
                hooks_dir = Path(hooks_tmp)
                fail_hook = hooks_dir / "pre-commit"
                fail_hook.write_text("#!/bin/sh\necho simulated hook failure >&2\nexit 1\n", encoding="utf-8")
                fail_hook.chmod(0o755)
                subprocess.run(["git", "config", "core.hooksPath", str(hooks_dir)], cwd=str(repo), check=True)

                active_task = repo / "tasks" / "active" / t1_name
                orig_task_text = active_task.read_text(encoding="utf-8")
                rc_fail = task_cli.main([
                    "--repo-root", str(repo),
                    "submit", t1,
                    "--summary", "demo fix",
                    "--sources", "KB-APEX-002",
                    "--traceability", "Scope#1 :: Demo.cls :: DemoTest.cls (asserts v == 1)",
                    "--ledger-dir", str(ledger_dir),
                    "--skip-verify",
                ])
                self.assertNotEqual(rc_fail, 0)
                # Task file MUST be rolled back to IN_PROGRESS without a Completion Record
                self.assertEqual(active_task.read_text(encoding="utf-8"), orig_task_text)

                # 2. Remove failing hook and submit -> succeeds and emits gitleaks-clean sanitized tool_evidence
                subprocess.run(["git", "config", "--unset", "core.hooksPath"], cwd=str(repo), check=True)
            rc_ok = task_cli.main([
                "--repo-root", str(repo),
                "submit", t1,
                "--summary", "demo fix",
                "--sources", "KB-APEX-002",
                "--traceability", "Scope#1 :: Demo.cls :: DemoTest.cls (asserts v == 1); AC#1 :: Demo.cls :: DemoTest.cls (asserts non-empty)",
                "--ledger-dir", str(ledger_dir),
                "--skip-verify",
            ])
            self.assertEqual(rc_ok, 0)
            submitted = subprocess.check_output(
                ["git", "show", f"task/{t1}:tasks/active/{t1_name}"],
                cwd=str(repo), text=True, encoding="utf-8",
            )
            self.assertIn("EV-001-123456", submitted)
            self.assertIn("| npm run verify 2>&1 | PASS", submitted)
            self.assertNotIn("devuser", submitted)
            self.assertIn("<USER_HOME>", submitted)
            self.assertIn("| Scope#1 | Demo.cls | DemoTest.cls (asserts v == 1) |", submitted)
            self.assertIn("| AC#1 | Demo.cls | DemoTest.cls (asserts non-empty) |", submitted)

    def test_traceability_rejects_placeholders(self) -> None:
        for bad in ("", "none", "N/A", "todo", "short"):
            with self.assertRaises(RuntimeError):
                task_cli.format_traceability_table(bad)

    def test_traceability_requires_multiple_rows_for_multi_scope_task(self) -> None:
        task_md = (
            "# Demo\n\n## Scope\n1. First rule\n2. Second rule\n3. Third rule\n4. Fourth rule\n\n"
            "## Acceptance Criteria\n1. Ignored section\n"
        )
        self.assertEqual(task_cli.count_scope_items(task_md), 4)
        with self.assertRaises(RuntimeError):
            task_cli.format_traceability_table(
                "Scope#1 :: Foo.cls :: FooTest.cls (asserts everything)",
                min_rows=3,
            )
        rows = task_cli.format_traceability_table(
            "Scope#1 :: Foo.a :: FooTest.t1 (asserts a); "
            "Scope#2 :: Foo.b :: FooTest.t2 (asserts b); "
            "Scope#3 :: Foo.c :: FooTest.t3 (asserts c)",
            min_rows=3,
        )
        self.assertEqual(sum(1 for line in rows if line.startswith("| Scope#")), 3)

    def test_submit_commits_stubs_in_code_bucket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            t1 = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", t1]), 0)

            stub_dir = repo / "stubs" / "main" / "default" / "classes"
            stub_dir.mkdir(parents=True, exist_ok=True)
            (stub_dir / "Exceptions.cls").write_text(
                "public virtual class Exceptions { public class TechnicalException extends Exception {} }\n",
                encoding="utf-8",
            )
            (stub_dir / "Exceptions.cls-meta.xml").write_text(
                "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                "<ApexClass xmlns=\"http://soap.sforce.com/2006/04/metadata\">"
                "<apiVersion>60.0</apiVersion><status>Active</status></ApexClass>\n",
                encoding="utf-8",
            )

            rc = task_cli.main([
                "--repo-root", str(repo),
                "submit", t1,
                "--summary", "add Exceptions stub",
                "--sources", "KB-APEX-001",
                "--traceability", "Scope#1 :: stubs/Exceptions.cls :: validate:org (compiles on devorg)",
                "--skip-verify",
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(task_cli.current_branch(repo), "master")
            self.assertEqual(task_cli.status_porcelain(repo), [])

            stub_on_branch = subprocess.check_output(
                ["git", "show", f"task/{t1}:stubs/main/default/classes/Exceptions.cls"],
                cwd=str(repo),
                text=True,
                encoding="utf-8",
            )
            self.assertIn("TechnicalException", stub_on_branch)

    def test_submit_deduplicates_pre_commit_verify_while_keeping_gates_and_manual_verify(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            repo = tmp_root / "repo"
            repo.mkdir()
            log_file = tmp_root / "hook-events.log"
            self._init_repo(repo)

            # Install real pre-commit hook and real ledger verifier into temp repo
            (repo / "scripts" / "githooks").mkdir(parents=True, exist_ok=True)
            for rel in (
                "scripts/githooks/pre-commit",
                "scripts/harness_config.py",
                "scripts/verify-tool-ledger.py",
                "scripts/tool_ledger.py",
            ):
                dst = repo / rel
                dst.write_bytes((ROOT / rel).read_bytes())
                if rel.endswith("pre-commit"):
                    dst.chmod(0o755)

            pkg = {
                "name": "test-submit-dedup",
                "private": True,
                "scripts": {
                    "security:staged": "node -e \"require('fs').appendFileSync(process.env.HOOK_LOG, 'security:staged\\n')\"",
                    "validate:docs": "node -e \"require('fs').appendFileSync(process.env.HOOK_LOG, 'validate:docs\\n')\"",
                    "verify:ledger": "node -e \"require('fs').appendFileSync(process.env.HOOK_LOG, 'verify:ledger\\n')\" && python scripts/verify-tool-ledger.py --staged",
                    "verify": "node -e \"require('fs').appendFileSync(process.env.HOOK_LOG, 'verify\\n')\"",
                },
            }
            (repo / ".gitignore").write_text(
                (repo / ".gitignore").read_text(encoding="utf-8") + "__pycache__/\n*.pyc\n",
                encoding="utf-8",
            )
            (repo / "package.json").write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add real pre-commit hook and scripts"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "config", "core.hooksPath", "scripts/githooks"], cwd=str(repo), check=True, capture_output=True)

            prev_hook_log = os.environ.get("HOOK_LOG")
            os.environ["HOOK_LOG"] = str(log_file)
            try:
                t1 = "20261203000001"
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", t1]), 0)
                (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                    "public with sharing class Demo { public Integer n = 1; }\n",
                    encoding="utf-8",
                )

                # Case A: Full task:submit -> runs npm run verify ONCE, pre-commit skips duplicate verify
                # while still running security:staged, validate:docs, and verify:ledger on both commits.
                log_file.write_text("", encoding="utf-8")
                rc = task_cli.main([
                    "--repo-root", str(repo),
                    "submit", t1,
                    "--summary", "deduplicated verify submit",
                    "--sources", "KB-APEX-001",
                    "--traceability", "Scope#1 :: Demo.cls :: DemoTest.cls (asserts n == 1)",
                ])
                self.assertEqual(rc, 0)
                self.assertEqual(task_cli.current_branch(repo), "master")
                self.assertEqual(task_cli.status_porcelain(repo), [])

                events = [ln.strip() for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertEqual(events.count("verify"), 1, f"Expected verify exactly once, got: {events}")
                self.assertEqual(events.count("security:staged"), 2, f"Expected security:staged on [code] and [ops], got: {events}")
                self.assertEqual(events.count("validate:docs"), 2, f"Expected validate:docs on [code] and [ops], got: {events}")
                self.assertEqual(events.count("verify:ledger"), 2, f"Expected verify:ledger on [code] and [ops], got: {events}")
                self.assertEqual(list((repo / ".supervisor").glob("submit-verify-*.json")), [])

                # Case B: Manual git commit on task/* with a forged TASK_CLI_VERIFY_NONCE MUST still run verify
                subprocess.run(["git", "checkout", f"task/{t1}"], cwd=str(repo), check=True, capture_output=True)
                (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                    "public with sharing class Demo { public Integer n = 2; }\n",
                    encoding="utf-8",
                )
                subprocess.run(["git", "add", "src/main/default/classes/Demo.cls"], cwd=str(repo), check=True, capture_output=True)
                log_file.write_text("", encoding="utf-8")
                forged_env = os.environ.copy()
                forged_env["TASK_CLI_VERIFY_NONCE"] = "0123456789abcdef0123456789abcdef"
                res_manual = subprocess.run(
                    ["git", "commit", "-m", "manual commit with forged nonce"],
                    cwd=str(repo),
                    env=forged_env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res_manual.returncode, 0, res_manual.stdout + res_manual.stderr)
                manual_events = [ln.strip() for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertEqual(manual_events.count("verify"), 1, f"Forged nonce must NOT skip verify: {manual_events}")

                # Case C: task:submit --skip-verify MUST NOT issue a receipt, so pre-commit still runs verify
                (repo / "src" / "main" / "default" / "classes" / "Demo.cls").write_text(
                    "public with sharing class Demo { public Integer n = 3; }\n",
                    encoding="utf-8",
                )
                log_file.write_text("", encoding="utf-8")
                rc_skip = task_cli.main([
                    "--repo-root", str(repo),
                    "submit", t1,
                    "--summary", "skip verify flag check",
                    "--sources", "KB-APEX-001",
                    "--traceability", "Scope#1 :: Demo.cls :: DemoTest.cls (asserts n == 3)",
                    "--skip-verify",
                ])
                self.assertEqual(rc_skip, 0)
                skip_events = [ln.strip() for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertEqual(skip_events.count("verify"), 1, f"--skip-verify must still trigger pre-commit verify: {skip_events}")
            finally:
                if prev_hook_log is None:
                    os.environ.pop("HOOK_LOG", None)
                else:
                    os.environ["HOOK_LOG"] = prev_hook_log

    def test_task_run_tracker_classification_spec_parsing_and_insights(self) -> None:
        trt = _load("task_run_tracker", SCRIPTS_DIR / "task_run_tracker.py")

        self.assertEqual(trt.classify_failure("npm run validate:org", "ETIMEDOUT connecting to devorg"), "infrastructure")
        self.assertEqual(trt.classify_failure("npm run task:submit", "[task-cli ERROR] --traceability is required"), "tool_usage")
        self.assertEqual(trt.classify_failure("edit", "old_string not found in file"), "tool_usage")
        self.assertEqual(trt.classify_failure("npm run verify", "System.AssertException: Expected 1, Actual 0"), "implementation")
        self.assertEqual(trt.classify_failure("echo hello", "something weird"), "unknown")

        spec = trt.parse_task_spec_metrics(
            "# 20261203000099 — Complex Task\n\n"
            "- type: feature\n"
            "- depends_on: [20261203000001, 20261203000002]\n"
            "- estimated_code_lines: 260\n"
            "- estimated_text_lines: 40\n"
            "- estimated_total_lines: 300\n\n"
            "## Scope\n"
            "1. First item\n"
            "2. Second item\n"
            "3. Third item\n"
            "4. Fourth item\n\n"
            "## Acceptance Criteria\n"
            "- [ ] AC one\n"
            "- [ ] AC two\n"
        )
        self.assertEqual(spec["task_type"], "feature")
        self.assertEqual(spec["estimated_code_lines"], 260)
        self.assertEqual(spec["estimated_text_lines"], 40)
        self.assertEqual(spec["estimated_total_lines"], 300)
        self.assertEqual(spec["scope_item_count"], 4)
        self.assertEqual(spec["acceptance_criteria_count"], 2)
        self.assertEqual(spec["depends_on_count"], 2)
        self.assertGreater(spec["spec_chars"], 20)

        insights = trt.summarize_planning_insights([
            {
                "task_id": "20261203000001",
                "trigger": "auto_block",
                "dominant_failure_class": "implementation",
                "estimated_total_lines": 240,
                "scope_item_count": 4,
                "wip_total_lines": 180,
                "wip_src_files": 4,
                "wip_max_file_lines": 250,
                "compaction_count": 2,
            },
            {
                "task_id": "20261203000002",
                "trigger": "manual_block",
                "dominant_failure_class": "tool_usage",
                "estimated_total_lines": 320,
                "scope_item_count": 6,
                "wip_total_lines": 220,
                "wip_src_files": 4,
                "wip_max_file_lines": 300,
                "compaction_count": 1,
            },
        ])
        self.assertEqual(insights["count"], 2)
        self.assertEqual(insights["distinct_tasks"], 2)
        self.assertEqual(insights["by_trigger"], {"auto_block": 1, "manual_block": 1})
        self.assertEqual(insights["by_failure_class"], {"implementation": 1, "tool_usage": 1})
        joined_recs = "\n".join(insights["recommendations"])
        self.assertIn("estimated_total_lines to <= 210", joined_recs)
        self.assertIn("Scope items <= 4", joined_recs)
        self.assertIn("Split tasks touching > 3 src/ files", joined_recs)
        self.assertIn("largest single src/ file <= 220 lines", joined_recs)

    def test_two_unfinished_runs_hard_stop_escalates_without_commit_and_collects_metrics(self) -> None:
        import contextlib
        import io

        tl = _load("tool_ledger", SCRIPTS_DIR / "tool_ledger.py")
        trt = _load("task_run_tracker", SCRIPTS_DIR / "task_run_tracker.py")

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            t1 = "20261203000001"
            t1_name = "20261203000001-bugfix-20261129053500-demo-fix.md"
            t1_todo = repo / "tasks" / "todo" / t1_name
            t1_todo.write_text(
                "# 20261203000001 — Demo Fix\n\n"
                "- type: bugfix\n"
                "- depends_on: []\n"
                "- state: READY\n"
                "- review: NOT_REQUESTED\n"
                "- role: developer\n"
                "- estimated_code_lines: 240\n"
                "- estimated_total_lines: 240\n"
                "- allowed_test_edits: [src/main/default/classes/DemoTest.cls]\n\n"
                "## Scope\n"
                "1. Refactor Demo service\n"
                "2. Add DemoHelper utility\n"
                "3. Handle null edge case\n"
                "4. Update DemoTest coverage\n\n"
                "## Acceptance Criteria\n"
                "- [ ] Compiles cleanly\n"
                "- [ ] Passes Apex unit tests\n"
                "- [ ] Handles nulls\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "enrich task spec with sizing headers"], cwd=str(repo), check=True, capture_output=True)

            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", t1]), 0)
            self.assertEqual(task_cli.current_branch(repo), f"task/{t1}")

            # Create WIP across 3 src/ files (2 prod + 1 test)
            classes_dir = repo / "src" / "main" / "default" / "classes"
            (classes_dir / "Demo.cls").write_text(
                "public with sharing class Demo {\n" + "    public Integer a = 1;\n" * 20 + "}\n",
                encoding="utf-8",
            )
            (classes_dir / "DemoHelper.cls").write_text(
                "public with sharing class DemoHelper {\n" + "    public static Integer helper() { return 1; }\n" * 10 + "}\n",
                encoding="utf-8",
            )
            (classes_dir / "DemoTest.cls").write_text(
                "@IsTest private class DemoTest {\n    @IsTest static void testOk() { System.assertEquals(1, 1); }\n}\n",
                encoding="utf-8",
            )

            ledger_dir = repo / ".supervisor" / "ledger"
            ledger_dir.mkdir(parents=True, exist_ok=True)
            (ledger_dir / "task-compactions.json").write_text(
                json.dumps({f"task/{t1}": 2}),
                encoding="utf-8",
            )

            # Unfinished Run #1 (session 1): compaction halt -> hard stop, NO auto-block yet
            (ledger_dir / "sess-run-1.compacted.json").write_text(
                json.dumps({
                    "session_id": "sess-run-1",
                    "branch": f"task/{t1}",
                    "session_compaction_count": 2,
                    "branch_compaction_count": 2,
                }),
                encoding="utf-8",
            )
            halt1 = guard_hook.check_pre_tool_use(
                {
                    "session_id": "sess-run-1",
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run verify"},
                },
                root=repo,
                ledger_dir=ledger_dir,
            )
            self.assertIsNotNone(halt1)
            self.assertIs(halt1.get("continue"), False)
            self.assertNotIn("decision", halt1)
            self.assertIn("COMPACTION_STOP", halt1["stopReason"])
            self.assertIn("Unfinished run 1/2", halt1["stopReason"])
            self.assertEqual(task_cli.current_branch(repo), f"task/{t1}")

            # The first compaction halt remains idempotent and keeps its specific stop reason in the same session.
            halt1_dup = guard_hook.check_pre_tool_use(
                {
                    "session_id": "sess-run-1",
                    "tool_name": "edit",
                    "tool_input": {"file_path": str(classes_dir / "Demo.cls")},
                },
                root=repo,
                ledger_dir=ledger_dir,
            )
            self.assertIsNotNone(halt1_dup)
            self.assertIs(halt1_dup.get("continue"), False)
            self.assertIn("COMPACTION_STOP", halt1_dup["stopReason"])
            self.assertIn("Unfinished run 1/2", halt1_dup["stopReason"])
            self.assertEqual(task_cli.current_branch(repo), f"task/{t1}")

            # Unfinished Run #2 (session 2): circuit breaker -> reaches 2/2 -> hard stop and reviewer escalation.
            for _ in range(6):
                tl.append_entry(
                    session_id="sess-run-2",
                    event_name="PostToolUseFailure",
                    tool_name="run_shell_command",
                    tool_input={"command": "npm run verify"},
                    error_text="System.AssertException: Assertion Failed: Expected: 1, Actual: 0",
                    ledger_dir=ledger_dir,
                )

            head_before_second_halt = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=str(repo), text=True, encoding="utf-8"
            ).strip()
            halt2 = guard_hook.check_pre_tool_use(
                {
                    "session_id": "sess-run-2",
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run verify"},
                },
                root=repo,
                ledger_dir=ledger_dir,
            )
            self.assertIsNotNone(halt2)
            self.assertIs(halt2.get("continue"), False)
            self.assertNotIn("decision", halt2)
            self.assertIn("REPEATED_UNFINISHED_RUNS", halt2["stopReason"])
            self.assertIn("circuit_breaker", halt2["stopReason"])
            self.assertIn("reviewer", halt2["stopReason"])
            self.assertIn("No repository commit was made", halt2["stopReason"])

            # The worker remains on its task branch with reviewable WIP, but the hook creates no Git commit.
            self.assertEqual(task_cli.current_branch(repo), f"task/{t1}")
            self.assertNotEqual(task_cli.status_porcelain(repo), [])
            head_after_second_halt = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=str(repo), text=True, encoding="utf-8"
            ).strip()
            self.assertEqual(head_after_second_halt, head_before_second_halt)

            task_on_branch = subprocess.check_output(
                ["git", "show", f"task/{t1}:tasks/active/{t1_name}"],
                cwd=str(repo), text=True, encoding="utf-8",
            )
            self.assertIn("- state: IN_PROGRESS", task_on_branch)
            self.assertNotIn("## Block Metrics", task_on_branch)

            # A later local-agent session on the same task branch remains locked until reviewer action.
            halt3 = guard_hook.check_pre_tool_use(
                {
                    "session_id": "sess-run-3",
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run verify"},
                },
                root=repo,
                ledger_dir=ledger_dir,
            )
            self.assertIsNotNone(halt3)
            self.assertIs(halt3.get("continue"), False)
            self.assertIn("assigned to reviewer and locked", halt3["stopReason"])

            helper_on_branch = (classes_dir / "DemoHelper.cls").read_text(encoding="utf-8")
            self.assertIn("class DemoHelper", helper_on_branch)

            # Verify structured JSONL planning metrics record
            records = trt.load_blocked_task_metrics(ledger_dir=ledger_dir)
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec["task_id"], t1)
            self.assertEqual(rec["trigger"], "auto_escalation")
            self.assertFalse(rec["auto_block_committed"])
            self.assertEqual(rec["unfinished_runs"], 2)
            self.assertEqual(rec["run_reasons"], ["compaction_halt", "circuit_breaker"])
            self.assertEqual(rec["estimated_total_lines"], 240)
            self.assertEqual(rec["scope_item_count"], 4)
            self.assertEqual(rec["acceptance_criteria_count"], 3)
            self.assertEqual(rec["wip_src_files"], 3)
            self.assertEqual(rec["wip_prod_files"], 2)
            self.assertEqual(rec["wip_test_files"], 1)
            self.assertEqual(rec["compaction_count"], 2)
            self.assertEqual(rec["dominant_failure_class"], "implementation")
            self.assertEqual(rec["shell_failures"], 6)
            self.assertTrue(trt.is_task_auto_blocked(t1, ledger_dir=ledger_dir))
            run_state = trt.get_task_run_state(t1, ledger_dir=ledger_dir)
            self.assertEqual(run_state["escalation_reason"], "REPEATED_UNFINISHED_RUNS")
            self.assertEqual(run_state["escalation_role"], "reviewer")
            self.assertEqual(run_state["runs"][1]["failure_count"], 6)
            self.assertTrue(run_state["runs"][1]["error_signature"])

            # Reviewer-facing status surfaces the durable escalation rather than a runnable ACTIVE task.
            status_buf = io.StringIO()
            with contextlib.redirect_stdout(status_buf):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "status"]), 0)
            status_out = status_buf.getvalue()
            self.assertIn("ACTIVE (0):", status_out)
            self.assertIn("ESCALATED (1):", status_out)
            self.assertIn("REPEATED_UNFINISHED_RUNS → reviewer", status_out)

            # Reviewer CLI: `task-cli.py metrics` (table + --json)
            buf_table = io.StringIO()
            with contextlib.redirect_stdout(buf_table):
                rc_m = task_cli.main(["--repo-root", str(repo), "metrics", "--ledger-dir", str(ledger_dir)])
            self.assertEqual(rc_m, 0)
            table_out = buf_table.getvalue()
            self.assertIn("Blocked-Task Planning Metrics: 1 block event(s)", table_out)
            self.assertIn("estimated_total_lines to <= 180", table_out)
            self.assertIn("Scope items <= 3", table_out)
            self.assertIn("Split tasks touching > 2 src/ files", table_out)

            buf_json = io.StringIO()
            with contextlib.redirect_stdout(buf_json):
                rc_mj = task_cli.main(["--repo-root", str(repo), "metrics", "--json", "--ledger-dir", str(ledger_dir)])
            self.assertEqual(rc_mj, 0)
            parsed = json.loads(buf_json.getvalue())
            self.assertEqual(parsed["summary"]["count"], 1)
            self.assertEqual(len(parsed["records"]), 1)

            # Reviewer resolution discards this synthetic task WIP, returns to master, and requeues.
            subprocess.run(
                ["git", "checkout", "HEAD", "--", "src/main/default/classes/Demo.cls"],
                cwd=str(repo), check=True, capture_output=True,
            )
            for name in ("DemoHelper.cls", "DemoTest.cls"):
                (classes_dir / name).unlink()
            subprocess.run(["git", "checkout", "master"], cwd=str(repo), check=True, capture_output=True)
            rc_rq = task_cli.main(["--repo-root", str(repo), "requeue", t1, "--ledger-dir", str(ledger_dir)])
            self.assertEqual(rc_rq, 0)
            self.assertNotIn("## Block Metrics", (repo / "tasks" / "todo" / t1_name).read_text(encoding="utf-8"))
            self.assertEqual(trt.get_task_run_state(t1, ledger_dir=ledger_dir), {})

    def test_multiple_halt_sources_in_one_session_count_as_one_unfinished_run(self) -> None:
        trt = _load("task_run_tracker", SCRIPTS_DIR / "task_run_tracker.py")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            ledger_dir = repo / ".supervisor" / "ledger"
            sid = "same-session-two-halt-sources"
            task_id = "20261203000001"
            branch = f"task/{task_id}"

            trt.record_unfinished_run(
                task_id=task_id,
                branch=branch,
                session_id=sid,
                reason="circuit_breaker",
                detail="first halt",
                run_key=sid,
                root=repo,
                ledger_dir=ledger_dir,
            )
            (ledger_dir / f"{sid}.compacted.json").write_text(
                json.dumps({
                    "session_id": sid,
                    "branch": branch,
                    "session_compaction_count": 2,
                    "branch_compaction_count": 2,
                }),
                encoding="utf-8",
            )

            result = guard_hook.check_pre_tool_use(
                {
                    "session_id": sid,
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run verify"},
                },
                root=repo,
                ledger_dir=ledger_dir,
                branch=branch,
            )

            self.assertIsNotNone(result)
            self.assertIs(result.get("continue"), False)
            self.assertIn("COMPACTION_STOP", result["stopReason"])
            self.assertIn("Unfinished run 1/2", result["stopReason"])
            self.assertNotIn("REPEATED_UNFINISHED_RUNS", result["stopReason"])
            run_state = trt.get_task_run_state(task_id, ledger_dir=ledger_dir)
            self.assertEqual(run_state["consecutive_unfinished"], 1)
            self.assertEqual(len(run_state["runs"]), 1)
            self.assertEqual(run_state["runs"][0]["reason"], "circuit_breaker")

    def test_unfinished_run_limit_cannot_be_raised_above_two(self) -> None:
        trt = _load("task_run_tracker", SCRIPTS_DIR / "task_run_tracker.py")
        with patch.dict(os.environ, {"HARNESS_MAX_UNFINISHED_RUNS": "9"}):
            self.assertEqual(trt.max_unfinished_runs(), 2)

    def test_subtask_files_use_short_hash_headers_and_pass_gitleaks(self) -> None:
        import contextlib
        import io
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            ledger_dir = repo / ".supervisor" / "ledger"
            task_cli.trt.record_unfinished_run(
                task_id=root_id, branch=f"task/{root_id}", session_id="gitleaks-check-session",
                reason="compaction_halt", run_key="gitleaks-check-session", root=repo, ledger_dir=ledger_dir,
            )
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-plan"]), 0)
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)
                payload = {
                    "steps": [
                        {"id": "S1", "title": "Update class", "artifact": "src/main/default/classes/Demo.cls#Demo.update"},
                        {"id": "S2", "title": "Update test", "artifact": "src/main/default/classes/DemoTest.cls#DemoTest.testUpdate"},
                    ],
                    "subtasks": [
                        {"title": "Implement update", "description": "Implement the update method.", "step_ids": ["S1"], "acceptance": ["Method updated."], "estimated_total_lines": 10},
                        {"title": "Test update", "description": "Test the update method.", "step_ids": ["S2"], "acceptance": ["Unit test passes."], "estimated_total_lines": 8},
                    ],
                }
                self.assertEqual(task_cli.main([
                    "--repo-root", str(repo), "subtask-create-batch", "--plan-json", json.dumps(payload, separators=(",", ":")),
                ]), 0)

            child_files = [
                p for q in ("todo", "active") for p in (repo / "tasks" / q).glob(f"{root_id}-[0-9][0-9]-*.md")
            ]
            self.assertEqual(len(child_files), 3)
            for child_file in child_files:
                content = child_file.read_text(encoding="utf-8")
                self.assertNotIn("- creation_key:", content)
                self.assertNotIn("- batch_key:", content)
                self.assertRegex(content, r"(?m)^- creation_hash:\s*[0-9a-f]{12}$")

            batch_children = [p for p in (repo / "tasks" / "todo").glob(f"{root_id}-[0-9][0-9]-*.md")]
            self.assertEqual(len(batch_children), 2)
            for batch_file in batch_children:
                self.assertRegex(batch_file.read_text(encoding="utf-8"), r"(?m)^- batch_hash:\s*[0-9a-f]{12}$")

            gitleaks_bin = shutil.which("gitleaks")
            if gitleaks_bin:
                cfg = ROOT / ".gitleaks.toml"
                res = subprocess.run(
                    [gitleaks_bin, "detect", "--no-git", "--source", str(repo / "tasks"), "--config", str(cfg), "--redact", "-v"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                )
                self.assertEqual(res.returncode, 0, f"gitleaks flagged generated subtask files:\n{res.stdout}\n{res.stderr}")

    def test_subtask_create_batch_flat_json_plan_file_and_hook_policy(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            root_id = "20261203000001"
            self.assertEqual(task_cli.main(["--repo-root", str(repo), "claim", root_id]), 0)
            ledger_dir = repo / ".supervisor" / "ledger"

            # Outside PLANNING_ONLY, writing .qwen/subtask-plan.json is still blocked.
            blocked_outside = guard_hook.check_pre_tool_use(
                {"tool_name": "write_file", "tool_input": {"file_path": ".qwen/subtask-plan.json"}},
                root=repo,
                ledger_dir=ledger_dir,
                branch=f"task/{root_id}",
            )
            self.assertIsNotNone(blocked_outside)
            self.assertEqual(blocked_outside["decision"], "block")

            # Enter PLANNING_ONLY via failure-triggered planner.
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    task_cli.main([
                        "--repo-root", str(repo), "subtask-plan",
                        "--trigger", "verify_failures", "--trigger-key", "streak:1",
                    ]),
                    0,
                )
                self.assertEqual(task_cli.main(["--repo-root", str(repo), "subtask-next"]), 0)

            # During PLANNING_ONLY: exact .qwen/subtask-plan.json write is allowed; other files stay blocked.
            self.assertIsNone(
                guard_hook.check_pre_tool_use(
                    {"tool_name": "write_file", "tool_input": {"file_path": ".qwen/subtask-plan.json"}},
                    root=repo,
                    ledger_dir=ledger_dir,
                    branch=f"task/{root_id}",
                )
            )
            for forbidden_path in (".qwen/settings.json", ".tool-out/subtask-plan.json", "src/main/default/classes/Demo.cls"):
                res = guard_hook.check_pre_tool_use(
                    {"tool_name": "write_file", "tool_input": {"file_path": forbidden_path}},
                    root=repo,
                    ledger_dir=ledger_dir,
                    branch=f"task/{root_id}",
                )
                self.assertIsNotNone(res, f"Expected block for {forbidden_path}")
                self.assertEqual(res["decision"], "block")

            # Shell guard allows create-batch referencing .qwen/subtask-plan.json, and still blocks .tool-out/ access.
            self.assertIsNone(
                guard_hook.check_pre_tool_use(
                    {
                        "tool_name": "run_shell_command",
                        "tool_input": {"command": "npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json"},
                    },
                    root=repo,
                    ledger_dir=ledger_dir,
                    branch=f"task/{root_id}",
                )
            )
            blocked_log = guard_hook.check_pre_tool_use(
                {
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "npm run task:subtask-create-batch -- --plan-file .tool-out/agent-1.out"},
                },
                root=repo,
                ledger_dir=ledger_dir,
                branch=f"task/{root_id}",
            )
            self.assertIsNotNone(blocked_log)
            self.assertEqual(blocked_log["decision"], "block")

            # Write flat JSON array (item 1 uses plain file path without #symbol; item 2 omits estimated_lines & description).
            plan_file = repo / ".qwen" / "subtask-plan.json"
            plan_file.parent.mkdir(parents=True, exist_ok=True)
            flat_plan = [
                {
                    "title": "Fix API response parser",
                    "artifact": "src/main/default/classes/Demo.cls",
                    "acceptance": "Valid response unit test passes",
                    "estimated_lines": 20,
                },
                {
                    "title": "Add error mapping tests",
                    "artifacts": [
                        "src/main/default/classes/DemoTest.cls#testNull",
                        "src/main/default/classes/DemoTest.cls#testError",
                    ],
                    "acceptance": ["Null test passes", "Error mapping test passes"],
                },
            ]
            plan_file.write_text(json.dumps(flat_plan, indent=2), encoding="utf-8")

            # Reject path traversal outside repo root.
            err_buf = io.StringIO()
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stderr(err_buf):
                self.assertEqual(
                    task_cli.main([
                        "--repo-root", str(repo), "subtask-create-batch", "--plan-file", "../outside.json",
                    ]),
                    1,
                )
            self.assertIn("INVALID_SUBTASK_BATCH", err_buf.getvalue())

            # Create batch from flat JSON file and verify idempotent replay.
            with patch.object(task_cli, "DEFAULT_ROOT", repo), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    task_cli.main([
                        "--repo-root", str(repo), "subtask-create-batch", "--plan-file", ".qwen/subtask-plan.json",
                    ]),
                    0,
                )
                self.assertEqual(
                    task_cli.main([
                        "--repo-root", str(repo), "subtask-create-batch", "--plan-file", ".qwen/subtask-plan.json",
                    ]),
                    0,
                )

            batch_children = sorted((repo / "tasks" / "todo").glob(f"{root_id}-[0-9][0-9]-*.md"))
            self.assertEqual(len(batch_children), 2)
            text0 = batch_children[0].read_text(encoding="utf-8")
            text1 = batch_children[1].read_text(encoding="utf-8")
            self.assertIn("src/main/default/classes/Demo.cls#Demo", text0)
            self.assertIn("Valid response unit test passes", text0)
            self.assertIn("src/main/default/classes/DemoTest.cls#testNull", text1)
            self.assertIn("src/main/default/classes/DemoTest.cls#testError", text1)

    def test_guard_blocks_outside_workspace_writes_except_qwen_automemory(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            (repo / "src" / "main" / "default" / "classes").mkdir(parents=True)
            fake_home = tmp_path / "fake-home"
            fake_home.mkdir()
            ldir = tmp_path / "ledger"
            ldir.mkdir()

            with patch.object(Path, "home", return_value=fake_home):
                # 1. Absolute path outside repo -> blocked
                outside_abs = tmp_path / "outside.txt"
                res_abs = guard_hook.check_pre_tool_use(
                    {"tool_name": "write_file", "tool_input": {"file_path": str(outside_abs)}},
                    root=repo,
                    ledger_dir=ldir,
                    branch="task/20990101000001",
                )
                self.assertIsNotNone(res_abs)
                self.assertEqual(res_abs["decision"], "block")
                self.assertIn("outside repository workspace", res_abs["reason"])

                # 2. OS temp directory file -> blocked (strict Variant A)
                temp_probe = Path(tempfile.gettempdir()) / "T16Check.java"
                res_tmp = guard_hook.check_pre_tool_use(
                    {"tool_name": "write_file", "tool_input": {"file_path": str(temp_probe)}},
                    root=repo,
                    ledger_dir=ldir,
                    branch="task/20990101000001",
                )
                self.assertIsNotNone(res_tmp)
                self.assertEqual(res_tmp["decision"], "block")

                # 3. Relative path traversal ('../' and 'src/../../') -> blocked
                for rel_escape in ("../outside.txt", "src/../../outside.cls"):
                    res_rel = guard_hook.check_pre_tool_use(
                        {"tool_name": "edit", "tool_input": {"file_path": rel_escape}},
                        root=repo,
                        ledger_dir=ldir,
                        branch="task/20990101000001",
                    )
                    self.assertIsNotNone(res_rel, f"Expected block for {rel_escape}")
                    self.assertEqual(res_rel["decision"], "block")

                # 4. Qwen config & non-.md files under ~/.qwen/ -> blocked
                for bad_qwen in (
                    fake_home / ".qwen" / "settings.json",
                    fake_home / ".qwen" / "projects" / "demo" / "memory" / "helper.py",
                    fake_home / ".qwen" / "projects" / "demo" / "memory" / ".." / ".." / "settings.json",
                ):
                    res_qwen = guard_hook.check_pre_tool_use(
                        {"tool_name": "write_file", "tool_input": {"file_path": str(bad_qwen)}},
                        root=repo,
                        ledger_dir=ldir,
                        branch="task/20990101000001",
                    )
                    self.assertIsNotNone(res_qwen, f"Expected block for {bad_qwen}")
                    self.assertEqual(res_qwen["decision"], "block")

                # 5. Qwen project AutoMemory markdown (~/.qwen/projects/<slug>/memory/*.md) -> allowed
                good_mem = fake_home / ".qwen" / "projects" / "crm-pkg-qwen" / "memory" / "MEMORY.md"
                res_mem = guard_hook.check_pre_tool_use(
                    {"tool_name": "write_file", "tool_input": {"file_path": str(good_mem)}},
                    root=repo,
                    ledger_dir=ldir,
                    branch="task/20990101000001",
                )
                self.assertIsNone(res_mem)

                # 6. Normal in-repo deliverable file on task/<id> -> allowed
                res_in_repo = guard_hook.check_pre_tool_use(
                    {"tool_name": "edit", "tool_input": {"file_path": "src/main/default/classes/Demo.cls"}},
                    root=repo,
                    ledger_dir=ldir,
                    branch="task/20990101000001",
                )
                self.assertIsNone(res_in_repo)


if __name__ == "__main__":
    unittest.main()
