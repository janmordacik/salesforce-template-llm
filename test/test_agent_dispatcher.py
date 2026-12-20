#!/usr/bin/env python3
"""Unit and integration tests for Project Dispatcher (agent_loop.py + acp-dispatcher.py)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_loop as al  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


acp_mod = _load_module("acp_dispatcher_mod", SCRIPTS / "acp-dispatcher.py")
guard_mod = _load_module("task_guard_hook_disp", SCRIPTS / "task-guard-hook.py")


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout.strip()


def _init_temp_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "master")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "tasks" / "todo").mkdir(parents=True)
    (repo / "tasks" / "active").mkdir(parents=True)
    (repo / "tasks" / "done").mkdir(parents=True)
    (repo / "ops").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "worker" / "skills" / "roles" / "developer").mkdir(parents=True)
    (repo / "worker" / "skills" / "roles" / "sf-reviewer").mkdir(parents=True)

    (repo / "worker" / "skills" / "roles" / "developer" / "SKILL.md").write_text(
        "# developer\n", encoding="utf-8"
    )
    (repo / "worker" / "skills" / "roles" / "sf-reviewer" / "SKILL.md").write_text(
        "# reviewer\n", encoding="utf-8"
    )

    # Minimal ops files expected by task-cli.py
    (repo / "tasks" / "ROOT.md").write_text("# ROOT\n\n| ID | State |\n|---|---|\n", encoding="utf-8")
    (repo / "ops" / "KANBAN.md").write_text("# KANBAN\n\n## READY\n\n## IN_PROGRESS\n\n## DONE\n", encoding="utf-8")
    (repo / "ops" / "STATUS.md").write_text("# STATUS\n\n- state: IDLE\n", encoding="utf-8")

    for name in ("harness_config.py", "task-cli.py", "task_run_tracker.py", "tool_ledger.py"):
        shutil.copy2(SCRIPTS / name, repo / "scripts" / name)

    for task_id, slug, role in (
        ("20261206220001", "first-feature", "developer"),
        ("20261206220002", "second-feature", "sf-developer"),
    ):
        (repo / "tasks" / "todo" / f"{task_id}-feature-ROOT-{slug}.md").write_text(
            f"# {task_id} — {slug}\n\n"
            f"- created_at: 2026-12-06T22:00:00+01:00\n"
            f"- type: feature\n"
            f"- role: {role}\n"
            f"- state: READY\n"
            f"- review: NOT_REQUESTED\n"
            f"- parent: ROOT\n"
            f"- depends_on: none\n\n"
            f"## Objective\n\nImplement {slug}.\n\n"
            f"## Scope\n\n1. `src/{slug}.txt` — create file.\n",
            encoding="utf-8",
        )

    (repo / ".gitignore").write_text("/.tool-out/\n/.supervisor/\n__pycache__/\n*.pyc\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init: temp dispatcher test repo")
    return repo


def _write_fake_worker_script(tmp: Path, *, sleep_sec: float = 0.0) -> Path:
    script = tmp / "fake_worker.py"
    script.write_text(
        """
import json, os, pathlib, subprocess, sys, time

root = pathlib.Path(sys.argv[1])
task_id = sys.argv[2]
model = sys.argv[3]
sleep_sec = float(sys.argv[4])

assert os.environ.get("HARNESS_SINGLE_TASK") == "1", "HARNESS_SINGLE_TASK must be 1"

print(json.dumps({
    "type": "system", "subtype": "init",
    "session_id": f"fake-{task_id}", "model": model or "mock-model"
}), flush=True)

print(json.dumps({
    "type": "assistant",
    "message": {"content": [{"type": "tool_use", "id": "tu-1", "name": "run_shell_command", "input": {"command": "npm run verify"}}]}
}), flush=True)

if sleep_sec > 0:
    time.sleep(sleep_sec)

# Simulate real task-cli submit: move active -> done (PENDING_CHANGE) on branch and return to master.
active_files = list((root / "tasks" / "active").glob(f"{task_id}-*.md"))
if active_files:
    src = active_files[0]
    text = src.read_text(encoding="utf-8").replace("- state: IN_PROGRESS", "- state: PENDING_CHANGE")
    done_dir = root / "tasks" / "done"
    done_dir.mkdir(parents=True, exist_ok=True)
    dst = done_dir / src.name
    dst.write_text(text, encoding="utf-8")
    src.unlink()
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", f"task({task_id})[ops]: submit {task_id} -> PENDING_CHANGE"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "checkout", "master"], cwd=str(root), check=True, capture_output=True)

print(json.dumps({
    "type": "user",
    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu-1", "is_error": False, "content": "[VERIFY-OUT] status=PASS exit=0 steps_passed=10/10"}]}
}), flush=True)

print(json.dumps({
    "type": "assistant",
    "message": {"content": [{"type": "text", "text": f"Completed {task_id}.\\n\\n[END_TURN]"}]}
}), flush=True)

print(json.dumps({
    "type": "result", "subtype": "success", "is_error": False,
    "duration_ms": 250, "num_turns": 2,
    "usage": {"input_tokens": 1200, "output_tokens": 90, "cache_read_input_tokens": 800},
    "result": f"Completed {task_id}.\\n\\n[END_TURN]"
}), flush=True)
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return script


class ProjectDispatcherUnitTests(unittest.TestCase):
    def test_role_normalization_and_skill_resolution(self) -> None:
        self.assertEqual(al.normalize_role("sf-developer"), "developer")
        self.assertEqual(al.normalize_role("developer"), "developer")
        self.assertEqual(al.normalize_role("SF-Senior-Reviewer"), "senior-reviewer")
        self.assertEqual(al.normalize_role("admin"), "admin")
        self.assertEqual(al.strip_model_provider_suffix("qwen4-35b(openai)"), "qwen4-35b")

        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            # Prefers prefix-free `developer/SKILL.md` even when raw role is `sf-developer`
            dev_skill = al.resolve_role_skill_path(repo, "sf-developer")
            self.assertIsNotNone(dev_skill)
            assert dev_skill is not None
            self.assertEqual(dev_skill.parent.name, "developer")
            # Falls back to legacy `sf-reviewer/SKILL.md` when only prefixed dir exists
            rev_skill = al.resolve_role_skill_path(repo, "reviewer")
            self.assertIsNotNone(rev_skill)
            assert rev_skill is not None
            self.assertEqual(rev_skill.parent.name, "sf-reviewer")

    def test_command_parser(self) -> None:
        self.assertEqual(acp_mod.parse_dispatcher_command("/status")["action"], "status")
        self.assertEqual(acp_mod.parse_dispatcher_command("status")["action"], "status")
        self.assertEqual(acp_mod.parse_dispatcher_command("help")["action"], "help")
        self.assertEqual(acp_mod.parse_dispatcher_command("run"), {"action": "run", "max_tasks": 10, "task_id": None, "role": None})
        self.assertEqual(acp_mod.parse_dispatcher_command("/run 3"), {"action": "run", "max_tasks": 3, "task_id": None, "role": None})
        self.assertEqual(acp_mod.parse_dispatcher_command("/run-one"), {"action": "run", "max_tasks": 1, "task_id": None})
        self.assertEqual(
            acp_mod.parse_dispatcher_command("run 20261206220001"),
            {"action": "run", "max_tasks": 1, "task_id": "20261206220001"},
        )
        self.assertEqual(
            acp_mod.parse_dispatcher_command("20261206220002"),
            {"action": "run", "max_tasks": 1, "task_id": "20261206220002"},
        )
        self.assertEqual(acp_mod.parse_dispatcher_command("co to umí?")["action"], "help")

    def test_single_task_guard_blocks_second_claim_only_when_env_set(self) -> None:
        payload = {
            "tool_name": "run_shell_command",
            "tool_input": {"command": "npm run task:claim -- 20261206220002"},
        }
        old = os.environ.get("HARNESS_SINGLE_TASK")
        try:
            os.environ["HARNESS_SINGLE_TASK"] = "1"
            blocked = guard_mod.check_pre_tool_use(payload, branch="master")
            self.assertIsNotNone(blocked)
            self.assertEqual(blocked["decision"], "block")
            self.assertIn("SINGLE_TASK_DISPATCH", blocked["reason"])

            # task:status remains allowed in single-task mode
            status_payload = {
                "tool_name": "run_shell_command",
                "tool_input": {"command": "npm run task:status"},
            }
            self.assertIsNone(guard_mod.check_pre_tool_use(status_payload, branch="master"))

            # When HARNESS_SINGLE_TASK is unset, task:claim is allowed
            os.environ.pop("HARNESS_SINGLE_TASK", None)
            self.assertIsNone(guard_mod.check_pre_tool_use(payload, branch="master"))
        finally:
            if old is None:
                os.environ.pop("HARNESS_SINGLE_TASK", None)
            else:
                os.environ["HARNESS_SINGLE_TASK"] = old


class ProjectDispatcherIntegrationTests(unittest.TestCase):
    def test_run_queue_spawns_fresh_worker_per_task_and_logs_events(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            fake_worker = _write_fake_worker_script(tmp)
            events: list[dict] = []

            def builder(task: al.TaskInfo, _prompt: str, model: str, r: Path) -> list[str]:
                return [sys.executable, str(fake_worker), str(r), task.task_id, model, "0"]

            results = al.run_queue(
                repo,
                max_tasks=5,
                model="qwen4-test-model",
                on_event=events.append,
                worker_cmd_builder=builder,
            )

            self.assertEqual(len(results), 2)
            self.assertEqual([r.task_id for r in results], ["20261206220001", "20261206220002"])
            self.assertTrue(all(r.outcome == "SUBMITTED" for r in results))
            self.assertTrue(all(r.role == "developer" for r in results))
            self.assertEqual(results[0].session_id, "fake-20261206220001")
            self.assertEqual(results[1].session_id, "fake-20261206220002")
            self.assertTrue(all((repo / r.log_rel_path).is_file() for r in results))
            self.assertTrue(any(e.get("type") == "queue_empty" for e in events))

            ev_log = repo / ".supervisor" / "ledger" / "agent-events.jsonl"
            self.assertTrue(ev_log.is_file())
            rows = [json.loads(line) for line in ev_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            outcomes = [r for r in rows if r.get("type") == "task_outcome"]
            self.assertEqual(len(outcomes), 2)

    def test_acp_server_handshake_run_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            fake_worker = _write_fake_worker_script(tmp)
            settings = tmp / "user-settings.json"
            settings.write_text(
                json.dumps(
                    {
                        "modelProviders": {
                            "openai": [
                                {"id": "mock-fast-35b", "name": "Mock Fast 35B", "baseUrl": "http://127.0.0.1:9"},
                                {"id": "mock-review-27b", "name": "Mock Review 27B", "baseUrl": "http://127.0.0.1:9"},
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )

            def builder(task: al.TaskInfo, _prompt: str, model: str, r: Path) -> list[str]:
                return [sys.executable, str(fake_worker), str(r), task.task_id, model, "0"]

            out_buf = io.StringIO()
            server = acp_mod.AcpDispatcherServer(
                default_root=repo,
                user_settings_path=settings,
                probe_server_url="",
                worker_cmd_builder=builder,
                stdin=io.StringIO(""),
                stdout=out_buf,
            )

            server.dispatch_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
            server.dispatch_message({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}})

            msgs = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
            init_resp = next(m for m in msgs if m.get("id") == 1)
            self.assertEqual(init_resp["result"]["agentInfo"]["title"], "Project Dispatcher")
            self.assertEqual(init_resp["result"]["agentInfo"]["name"], "project-dispatcher")

            new_resp = next(m for m in msgs if m.get("id") == 2)
            sid = new_resp["result"]["sessionId"]
            self.assertEqual(new_resp["result"]["models"]["currentModelId"], "mock-fast-35b")
            self.assertEqual(len(new_resp["result"]["models"]["availableModels"]), 2)

            # Switch model with `(openai)` suffix and run 1 task
            server.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/set_model",
                    "params": {"sessionId": sid, "modelId": "mock-review-27b(openai)"},
                }
            )
            server.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "/run-one"}]},
                }
            )
            # Wait for prompt thread to complete
            deadline = time.time() + 15
            while time.time() < deadline:
                parsed = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
                if any(m.get("id") == 4 for m in parsed):
                    break
                time.sleep(0.05)

            parsed = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
            prompt_resp = next(m for m in parsed if m.get("id") == 4)
            self.assertEqual(prompt_resp["result"]["stopReason"], "end_turn")
            updates = [m["params"]["update"]["sessionUpdate"] for m in parsed if m.get("method") == "session/update"]
            self.assertIn("tool_call", updates)
            self.assertIn("tool_call_update", updates)
            self.assertIn("plan", updates)
            self.assertIn("agent_message_chunk", updates)

            # Now test session/cancel cleanly kills a slow worker on task #2
            slow_worker = _write_fake_worker_script(tmp, sleep_sec=20.0)
            server.worker_cmd_builder = lambda task, _p, model, r: [
                sys.executable,
                str(slow_worker),
                str(r),
                task.task_id,
                model,
                "20",
            ]
            server.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "run"}]},
                }
            )
            time.sleep(0.8)
            server.dispatch_message({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})

            deadline2 = time.time() + 10
            while time.time() < deadline2:
                parsed2 = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
                if any(m.get("id") == 5 for m in parsed2):
                    break
                time.sleep(0.05)

            parsed2 = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
            cancel_resp = next(m for m in parsed2 if m.get("id") == 5)
            self.assertEqual(cancel_resp["result"]["stopReason"], "cancelled")

    def test_incomplete_worker_hands_off_wip_and_logs_to_fresh_resume_worker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            fake_worker = _write_fake_worker_script(tmp)
            # Worker #1 creates a WIP file and exits INCOMPLETE (no submit)
            wip_worker = tmp / "wip_worker.py"
            wip_worker.write_text(
                """
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
task_id = sys.argv[2]
(root / "src").mkdir(exist_ok=True)
(root / "src" / "partial_wip.txt").write_text("work in progress\\n", encoding="utf-8")
(root / ".tool-out").mkdir(exist_ok=True)
(root / ".tool-out" / "verify-20261206221500.out").write_text("[FAIL] test\\n", encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": f"wip-{task_id}", "model": "m"}), flush=True)
print(json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": False, "duration_ms": 100, "num_turns": 5}), flush=True)
""".strip()
                + "\n",
                encoding="utf-8",
            )

            seen_prompts: list[str] = []

            def builder(task: al.TaskInfo, prompt: str, model: str, r: Path) -> list[str]:
                seen_prompts.append(prompt)
                if len(seen_prompts) == 1:
                    return [sys.executable, str(wip_worker), str(r), task.task_id]
                return [sys.executable, str(fake_worker), str(r), task.task_id, model, "0"]

            results = al.run_queue(
                repo,
                max_tasks=1,
                target_task_id="20261206220001",
                model="mock-model",
                worker_cmd_builder=builder,
            )

            self.assertEqual(len(results), 2)
            self.assertEqual(results[0].outcome, "INCOMPLETE")
            self.assertEqual(results[1].outcome, "SUBMITTED")
            self.assertEqual(len(seen_prompts), 2)
            self.assertNotIn("RESUME HANDOFF", seen_prompts[0])
            self.assertIn("RESUME HANDOFF", seen_prompts[1])
            self.assertIn("src/partial_wip.txt", seen_prompts[1])
            self.assertIn("verify-20261206221500.out", seen_prompts[1])
            self.assertIn("Previous worker outcome: `INCOMPLETE`", seen_prompts[1])
            self.assertIn(Path(results[0].log_rel_path).name, seen_prompts[1])

    def test_install_air_dispatcher_merges_backs_up_and_uninstalls(self) -> None:
        mod = _load_module("install_air_dispatcher", SCRIPTS / "install-air-dispatcher.py")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            acp_path = tmp / ".jetbrains" / "acp.json"
            acp_path.parent.mkdir(parents=True, exist_ok=True)
            initial = {
                "default_mcp_settings": {},
                "agent_servers": {
                    "Qwen Code (llama-server)": {"command": "node", "args": ["cli-entry.js", "--acp"]},
                },
            }
            acp_path.write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")

            # 1. Install in default multi-repo mode (no --repo-root pinned)
            res1 = mod.install_dispatcher(acp_config=acp_path)
            self.assertTrue(res1["changed"])
            self.assertTrue(Path(res1["backup"]).is_file())
            saved = json.loads(acp_path.read_text(encoding="utf-8"))
            self.assertIn("Qwen Code (llama-server)", saved["agent_servers"])
            self.assertIn("Project Dispatcher", saved["agent_servers"])
            entry = saved["agent_servers"]["Project Dispatcher"]
            self.assertEqual(len(entry["args"]), 1)
            self.assertTrue(entry["args"][0].endswith("acp-dispatcher.py"))
            self.assertNotIn("--repo-root", entry["args"])

            # 2. Idempotent second run makes no extra backup
            res2 = mod.install_dispatcher(acp_config=acp_path)
            self.assertFalse(res2["changed"])
            self.assertEqual(res2["backup"], "")

            # 3. Pinned repo root mode adds --repo-root
            res3 = mod.install_dispatcher(acp_config=acp_path, pin_repo_root=tmp)
            self.assertTrue(res3["changed"])
            saved3 = json.loads(acp_path.read_text(encoding="utf-8"))
            self.assertIn("--repo-root", saved3["agent_servers"]["Project Dispatcher"]["args"])

            # 4. Uninstall cleanly removes only Project Dispatcher
            res4 = mod.uninstall_dispatcher(acp_config=acp_path)
            self.assertTrue(res4["changed"])
            saved4 = json.loads(acp_path.read_text(encoding="utf-8"))
            self.assertIn("Qwen Code (llama-server)", saved4["agent_servers"])
            self.assertNotIn("Project Dispatcher", saved4["agent_servers"])

    def test_strict_unambiguous_commands_and_startup_help(self) -> None:
        # Freeform or ambiguous verbs must NOT trigger execution; they fall back to help.
        for text in ("pokračuj", "pracuj na projektu", "start", "go", "continue", "fronta"):
            parsed = acp_mod.parse_dispatcher_command(text)
            self.assertEqual(parsed["action"], "help", f"Expected help for {text!r}, got {parsed}")
            self.assertEqual(parsed.get("unknown"), text)

        # Unambiguous run forms work cleanly.
        self.assertEqual(
            acp_mod.parse_dispatcher_command("run --role developer 2"),
            {"action": "run", "max_tasks": 2, "task_id": None, "role": "developer"},
        )
        self.assertEqual(
            acp_mod.parse_dispatcher_command("run-one 20261129061450"),
            {"action": "run", "max_tasks": 1, "task_id": "20261129061450"},
        )

        # session/new immediately prints the command help reference on startup.
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            req_lines = [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}}),
            ]
            out_buf = io.StringIO()
            server = acp_mod.AcpDispatcherServer(
                default_root=repo,
                probe_server_url="",
                stdin=io.StringIO("\n".join(req_lines) + "\n"),
                stdout=out_buf,
            )
            self.assertEqual(server.serve_forever(), 0)
            msgs = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
            chunks = [
                m["params"]["update"]["content"]["text"]
                for m in msgs
                if m.get("method") == "session/update"
                and m.get("params", {}).get("update", {}).get("sessionUpdate") == "agent_message_chunk"
            ]
            startup_text = "".join(chunks)
            self.assertIn("Available commands:", startup_text)
            self.assertIn("`run`", startup_text)
            self.assertIn("`run-one`", startup_text)
            if acp_mod._DISPATCHER_REV:
                self.assertIn(f"rev {acp_mod._DISPATCHER_REV}", startup_text)
            self.assertIn("`status`", startup_text)

    def test_unwrap_npm_cmd_shim_resolves_node_and_cli_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cmd_path = tmp / "qwen.cmd"
            cmd_path.write_text("@ECHO off\n", encoding="utf-8")
            local_node = tmp / "node.exe"
            local_node.write_text("", encoding="utf-8")
            cli_entry = tmp / "node_modules" / "@qwen-code" / "qwen-code" / "cli-entry.js"
            cli_entry.parent.mkdir(parents=True, exist_ok=True)
            cli_entry.write_text("// entry\n", encoding="utf-8")

            unwrapped = al._unwrap_npm_cmd_shim(cmd_path)
            self.assertEqual(unwrapped, [str(local_node), str(cli_entry)])

    def test_acp_server_supports_session_load_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            settings_path = tmp / "settings.json"
            settings_path.write_text(
                json.dumps(
                    {
                        "modelProviders": {
                            "openai": [
                                {"id": "test-model", "name": "Test Model", "baseUrl": "http://127.0.0.1:8080/v1"}
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            saved_sid = "saved-session-1234"
            req_lines = [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "session/resume",
                        "params": {"sessionId": saved_sid, "cwd": str(repo)},
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "session/load",
                        "params": {"sessionId": saved_sid, "cwd": str(repo)},
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "session/prompt",
                        "params": {"sessionId": saved_sid, "prompt": [{"type": "text", "text": "status"}]},
                    }
                ),
            ]
            out_buf = io.StringIO()
            server = acp_mod.AcpDispatcherServer(
                default_root=repo,
                user_settings_path=settings_path,
                probe_server_url="",
                stdin=io.StringIO("\n".join(req_lines) + "\n"),
                stdout=out_buf,
            )
            self.assertEqual(server.serve_forever(), 0)
            msgs = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
            by_id = {m["id"]: m for m in msgs if "id" in m}

            init_caps = by_id[1]["result"]["agentCapabilities"]
            self.assertTrue(init_caps["loadSession"])
            self.assertIn("resume", init_caps["sessionCapabilities"])
            self.assertIn("models", by_id[2]["result"])
            self.assertIn("models", by_id[3]["result"])
            self.assertEqual(by_id[4]["result"]["stopReason"], "end_turn")

    def test_acp_subprocess_real_stdio_pipes_do_not_deadlock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            proc = subprocess.Popen(
                [sys.executable, "-u", str(SCRIPTS / "acp-dispatcher.py")],
                cwd=str(repo),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
                    + "\n"
                )
                proc.stdin.flush()
                init_resp = json.loads(proc.stdout.readline())
                self.assertEqual(init_resp["id"], 1)

                proc.stdin.write(
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}})
                    + "\n"
                )
                proc.stdin.flush()
                new_resp = json.loads(proc.stdout.readline())
                sid = new_resp["result"]["sessionId"]
                # Drain bootstrap updates (available_commands_update, plan, agent_message_chunk)
                for _ in range(3):
                    upd = json.loads(proc.stdout.readline())
                    self.assertEqual(upd["method"], "session/update")

                # Keep stdin OPEN (exact JetBrains Air condition) and send two sequential prompts!
                for req_id, prompt_text in ((3, "hello"), (4, "/status")):
                    proc.stdin.write(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "method": "session/prompt",
                                "params": {"sessionId": sid, "prompt": [{"type": "text", "text": prompt_text}]},
                            }
                        )
                        + "\n"
                    )
                    proc.stdin.flush()
                    got_result = None
                    deadline = time.monotonic() + 8.0
                    while time.monotonic() < deadline:
                        line = proc.stdout.readline()
                        self.assertTrue(line, "Unexpected EOF from acp-dispatcher subprocess")
                        obj = json.loads(line)
                        if obj.get("id") == req_id:
                            got_result = obj
                            break
                    self.assertIsNotNone(got_result, f"Timed out waiting for response to id={req_id}")
                    self.assertEqual(got_result["result"]["stopReason"], "end_turn")
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        if stream is not None:
                            stream.close()
                    except Exception:
                        pass
                proc.wait(timeout=5)

    def test_planning_only_fence_allows_subtask_create_batch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            _git(repo, "checkout", "-b", "task/20261206220001")
            (repo / "tasks" / "todo" / "20261206220001-feature-ROOT-first-feature.md").unlink()
            (repo / "tasks" / "active" / "20261206220001-feature-ROOT-first-feature.md").write_text(
                "# 20261206220001 — first-feature\n\n"
                "- state: IN_PROGRESS\n"
                "- parent: ROOT\n",
                encoding="utf-8",
            )
            (repo / "tasks" / "active" / "20261206220001-01-feature-20261206220001-plan-verify-recovery.md").write_text(
                "# 20261206220001-01 — Plan verify recovery\n\n"
                "- state: IN_PROGRESS\n"
                "- parent: 20261206220001\n"
                "- subtask_kind: planning\n"
                "- plan_trigger: verify_failures\n",
                encoding="utf-8",
            )
            ledger_dir = repo / ".supervisor" / "ledger"

            # subtask-create-batch MUST be allowed during PLANNING_ONLY (both python & npm forms)
            for cmd in (
                'python scripts/task-cli.py subtask-create-batch --parent 20261206220001 --plan-json "[{\\"title\\":\\"Fix NPE\\"}]"',
                "npm run task:subtask-create-batch -- --parent 20261206220001 --plan-file plan.json",
            ):
                res = guard_mod.check_pre_tool_use(
                    {"tool_name": "run_shell_command", "tool_input": {"command": cmd}},
                    branch="task/20261206220001",
                    root=repo,
                    ledger_dir=ledger_dir,
                )
                self.assertIsNone(res, f"PLANNING_ONLY should allow {cmd!r}, got {res}")

            # Single subtask-create remains blocked during PLANNING_ONLY
            blocked_single = guard_mod.check_pre_tool_use(
                {
                    "tool_name": "run_shell_command",
                    "tool_input": {
                        "command": 'python scripts/task-cli.py subtask-create --parent 20261206220001 --title "One"'
                    },
                },
                branch="task/20261206220001",
                root=repo,
                ledger_dir=ledger_dir,
            )
            self.assertIsNotNone(blocked_single)
            self.assertEqual(blocked_single["decision"], "block")
            self.assertIn("PLANNING_ONLY", blocked_single["reason"])

            # Direct edits remain blocked during PLANNING_ONLY
            blocked_edit = guard_mod.check_pre_tool_use(
                {"tool_name": "edit", "tool_input": {"file_path": str(repo / "src" / "Foo.cls")}},
                branch="task/20261206220001",
                root=repo,
                ledger_dir=ledger_dir,
            )
            self.assertIsNotNone(blocked_edit)
            self.assertEqual(blocked_edit["decision"], "block")
            self.assertIn("PLANNING_ONLY", blocked_edit["reason"])

    def test_acp_streams_qwen_thoughts_text_rich_tool_output_and_worker_notices(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            rich_worker = tmp / "rich_worker.py"
            rich_worker.write_text(
                """
import json, sys

print(json.dumps({"type": "system", "subtype": "init", "session_id": "rich-1", "model": "qwen-test"}), flush=True)
print(json.dumps({
    "type": "assistant",
    "message": {
        "usage": {"input_tokens": 500, "output_tokens": 80, "cache_read_input_tokens": 200},
        "content": [
            {"type": "thinking", "thinking": "Inspecting OrderService.cls for NullPointerException on confirmOverride."},
            {"type": "tool_use", "id": "tu-err", "name": "read_file", "input": {"file_path": "src/OrderService.cls"}}
        ]
    }
}), flush=True)
print(json.dumps({
    "type": "user",
    "message": {
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "tu-err",
                "is_error": True,
                "content": "Line 1: Apex test failed\\nLine 2: System.NullPointerException: Attempt to de-reference a null object\\nLine 3: Class.OrderService.buildRequest: line 147"
            }
        ]
    }
}), flush=True)
print(json.dumps({
    "type": "assistant",
    "message": {
        "usage": {"input_tokens": 700, "output_tokens": 60, "cache_read_input_tokens": 300},
        "content": [
            {"type": "text", "text": "Root cause isolated: src.confirmOverride is null in Apex unless guarded with == true."}
        ]
    }
}), flush=True)
print("INFO: Could not find files for the given pattern(s).", flush=True)
print("Reached max session turns for this session. Increase the number of turns by specifying maxSessionTurns.", flush=True)
""".strip()
                + "\n",
                encoding="utf-8",
            )

            out_buf = io.StringIO()
            server = acp_mod.AcpDispatcherServer(
                default_root=repo,
                probe_server_url="",
                worker_cmd_builder=lambda _t, _p, _m, _r: [sys.executable, str(rich_worker)],
                stdin=io.StringIO(""),
                stdout=out_buf,
            )
            server.dispatch_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
            server.dispatch_message({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}})
            msgs = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
            sid = next(m for m in msgs if m.get("id") == 2)["result"]["sessionId"]

            server.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "run 20261206220001"}]},
                }
            )
            deadline = time.time() + 15
            while time.time() < deadline:
                parsed = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
                if any(m.get("id") == 3 for m in parsed):
                    break
                time.sleep(0.05)

            parsed = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
            updates = [m["params"]["update"] for m in parsed if m.get("method") == "session/update"]

            thoughts = "".join(
                u["content"]["text"] for u in updates if u.get("sessionUpdate") == "agent_thought_chunk"
            )
            self.assertIn("NullPointerException on confirmOverride", thoughts)

            tool_calls = [u for u in updates if u.get("sessionUpdate") == "tool_call"]
            self.assertTrue(tool_calls)
            self.assertEqual(tool_calls[0].get("rawInput"), {"file_path": "src/OrderService.cls"})
            self.assertEqual(tool_calls[0].get("locations"), [{"path": "src/OrderService.cls"}])

            tool_updates = [u for u in updates if u.get("sessionUpdate") == "tool_call_update"]
            self.assertTrue(tool_updates)
            self.assertEqual(tool_updates[0].get("status"), "failed")
            tool_out_text = tool_updates[0]["content"][0]["content"]["text"]
            self.assertIn("Line 1: Apex test failed", tool_out_text)
            self.assertIn("Class.OrderService.buildRequest: line 147", tool_out_text)

            messages = "".join(
                u["content"]["text"] for u in updates if u.get("sessionUpdate") == "agent_message_chunk"
            )
            self.assertIn("Root cause isolated: src.confirmOverride is null", messages)
            self.assertIn("Tool error (`read_file: src/OrderService.cls`)", messages)
            self.assertIn("Worker notice:** Reached max session turns", messages)
            self.assertNotIn("Could not find files", messages)
            self.assertIn("turns `2`", messages)
            self.assertIn("tokens `1200 in / 140 out`", messages)

    def test_acp_persists_selected_model_across_restart_when_server_unloaded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            settings = tmp / "settings.json"
            settings.write_text(
                json.dumps(
                    {
                        "modelProviders": {
                            "openai": [
                                {"id": "big-gpu-model", "name": "Big GPU", "baseUrl": "http://127.0.0.1:8080/v1"},
                                {"id": "ram-model", "name": "RAM Only", "baseUrl": "http://127.0.0.1:8080/v1"},
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            out1 = io.StringIO()
            s1 = acp_mod.AcpDispatcherServer(
                default_root=repo,
                user_settings_path=settings,
                probe_server_url="",
                stdin=io.StringIO(""),
                stdout=out1,
            )
            s1.dispatch_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(repo)}})
            msgs1 = [json.loads(ln) for ln in out1.getvalue().splitlines() if ln.strip()]
            res1 = next(m for m in msgs1 if m.get("id") == 1)["result"]
            self.assertEqual(res1["models"]["currentModelId"], "big-gpu-model")
            sid1 = res1["sessionId"]

            s1.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "session/set_model",
                    "params": {"sessionId": sid1, "modelId": "ram-model"},
                }
            )

            # Simulate dispatcher restart + fresh session/new with no loaded server model
            out2 = io.StringIO()
            s2 = acp_mod.AcpDispatcherServer(
                default_root=repo,
                user_settings_path=settings,
                probe_server_url="",
                stdin=io.StringIO(""),
                stdout=out2,
            )
            s2.dispatch_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(repo)}})
            msgs2 = [json.loads(ln) for ln in out2.getvalue().splitlines() if ln.strip()]
            res2 = next(m for m in msgs2 if m.get("id") == 1)["result"]
            self.assertEqual(res2["models"]["currentModelId"], "ram-model")

    def test_preflight_unreachable_server_skips_claim_and_keeps_master_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            snap = al.inspect_queue(repo)
            task = snap.ready[0]
            orig_resolve = al._resolve_model_base_url
            orig_check = al.check_inference_server_reachable
            try:
                al._resolve_model_base_url = lambda _m, user_settings_path=None: "http://127.0.0.1:1/v1"
                al.check_inference_server_reachable = lambda _u, timeout=2.0: (False, "connection refused")
                res = al.run_single_task(
                    repo,
                    task,
                    mode="claim",
                    model="qwen3.6-35b-ram",
                )
            finally:
                al._resolve_model_base_url = orig_resolve
                al.check_inference_server_reachable = orig_check

            self.assertEqual(res.outcome, "FAILED")
            self.assertIn("Inference server unreachable", res.error)
            self.assertEqual(al.current_git_branch(repo), "master")
            self.assertEqual(al.git_dirty_count(repo), 0)
            self.assertEqual(len(al.inspect_queue(repo).active), 0)

    def test_worker_system_prompt_has_exact_submit_flags_and_no_pipe_example(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            task = al.inspect_queue(repo).ready[0]
            prompt = al.build_worker_system_prompt(task, repo)
            self.assertIn(f"npm run task:submit -- {task.task_id} --summary", prompt)
            self.assertIn("--sources", prompt)
            self.assertIn("--traceability", prompt)
            self.assertIn("--test-changes", prompt)
            self.assertIn("--blocker", prompt)
            self.assertNotIn("| sections latest", prompt)

    def test_post_result_hung_child_is_terminated_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            snap = al.inspect_queue(repo)
            task = snap.ready[0]
            worker_script = (
                "import json, sys, time; "
                "print(json.dumps({'type':'result','subtype':'success','is_error':False,'num_turns':2,'result':'ok'}), flush=True); "
                "time.sleep(60)"
            )
            orig_grace = al.POST_RESULT_EXIT_GRACE_SEC
            try:
                al.POST_RESULT_EXIT_GRACE_SEC = 0.2
                t0 = time.monotonic()
                res = al.run_single_task(
                    repo,
                    task,
                    mode="claim",
                    model="test-model",
                    worker_cmd_builder=lambda _t, _p, _m, _r: [sys.executable, "-c", worker_script],
                )
                elapsed = time.monotonic() - t0
            finally:
                al.POST_RESULT_EXIT_GRACE_SEC = orig_grace

            self.assertLess(elapsed, 8.0)
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(res.num_turns, 2)

    def test_worker_env_sets_default_stream_lifetime_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            snap = al.inspect_queue(repo)
            task = snap.ready[0]
            out_file = Path(td) / "env.txt"
            worker_script = (
                "import json, os; "
                f"open({str(out_file)!r}, 'w', encoding='utf-8').write(os.environ.get('QWEN_STREAM_MAX_LIFETIME_MS', '')); "
                "print(json.dumps({'type':'result','subtype':'success','is_error':False,'num_turns':1,'result':'ok'}), flush=True)"
            )
            prev = os.environ.pop("QWEN_STREAM_MAX_LIFETIME_MS", None)
            try:
                al.run_single_task(
                    repo,
                    task,
                    mode="claim",
                    model="test-model",
                    worker_cmd_builder=lambda _t, _p, _m, _r: [sys.executable, "-c", worker_script],
                )
            finally:
                if prev is not None:
                    os.environ["QWEN_STREAM_MAX_LIFETIME_MS"] = prev
            self.assertEqual(out_file.read_text(encoding="utf-8").strip(), "2700000")

    def test_parse_model_commands(self) -> None:
        self.assertEqual(acp_mod.parse_dispatcher_command("model"), {"action": "model", "target": ""})
        self.assertEqual(acp_mod.parse_dispatcher_command("/models"), {"action": "model", "target": ""})
        self.assertEqual(acp_mod.parse_dispatcher_command("model 2"), {"action": "model", "target": "2"})
        self.assertEqual(
            acp_mod.parse_dispatcher_command("/model qwen3.8-177b-polystrata"),
            {"action": "model", "target": "qwen3.8-177b-polystrata"},
        )

    def test_acp_config_options_and_chat_model_switch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = _init_temp_repo(tmp)
            settings = tmp / "settings.json"
            settings.write_text(
                json.dumps(
                    {
                        "modelProviders": {
                            "openai": [
                                {
                                    "id": "qwen3.8-177b",
                                    "name": "Qwen 177B Hybrid",
                                    "baseUrl": "http://127.0.0.1:8080/v1",
                                },
                                {
                                    "id": "qwen3.8-177b-polystrata",
                                    "name": "Qwen 177B PolyStrata HIP :8081",
                                    "baseUrl": "http://127.0.0.1:8081/v1",
                                },
                                {
                                    "id": "qwen4-35b-a3b",
                                    "name": "Qwen4 35B",
                                    "baseUrl": "http://127.0.0.1:8080/v1",
                                },
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            out = io.StringIO()
            server = acp_mod.AcpDispatcherServer(
                default_root=repo,
                user_settings_path=settings,
                probe_server_url="",
                stdin=io.StringIO(""),
                stdout=out,
            )
            server.dispatch_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(repo)}})
            msgs = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
            res1 = next(m for m in msgs if m.get("id") == 1)["result"]
            sid = res1["sessionId"]
            self.assertEqual(res1["configOptions"][0]["id"], "model")
            self.assertEqual(res1["configOptions"][0]["category"], "model")
            self.assertEqual(res1["configOptions"][0]["currentValue"], "qwen3.8-177b")
            self.assertEqual(len(res1["configOptions"][0]["options"]), 3)

            # Switch via ACP session/set_config_option
            server.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "session/set_config_option",
                    "params": {"sessionId": sid, "configId": "model", "value": "qwen4-35b-a3b"},
                }
            )
            msgs = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
            res2 = next(m for m in msgs if m.get("id") == 2)["result"]
            self.assertEqual(res2["configOptions"][0]["currentValue"], "qwen4-35b-a3b")

            # List models via chat `model`
            server.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "/model"}]},
                }
            )
            deadline = time.time() + 5
            while time.time() < deadline:
                msgs = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
                if any(m.get("id") == 3 for m in msgs):
                    break
                time.sleep(0.02)
            text_all = "".join(
                m["params"]["update"]["content"]["text"]
                for m in msgs
                if m.get("method") == "session/update"
                and m["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
            )
            self.assertIn("`qwen3.8-177b-polystrata`", text_all)
            self.assertIn("`qwen4-35b-a3b`", text_all)

            # Switch by 1-based number via chat `model 2`
            server.dispatch_message(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "model 2"}]},
                }
            )
            deadline = time.time() + 5
            while time.time() < deadline:
                msgs = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
                if any(m.get("id") == 4 for m in msgs):
                    break
                time.sleep(0.02)
            self.assertEqual(server._sessions[sid].model_id, "qwen3.8-177b-polystrata")
            state_path = repo / ".supervisor" / "dispatcher-state.json"
            self.assertEqual(
                json.loads(state_path.read_text(encoding="utf-8"))["last_model_id"],
                "qwen3.8-177b-polystrata",
            )
            cfg_updates = [
                m["params"]["update"]
                for m in msgs
                if m.get("method") == "session/update"
                and m["params"]["update"].get("sessionUpdate") == "config_option_update"
            ]
            self.assertTrue(cfg_updates)
            self.assertEqual(cfg_updates[-1]["configOptions"][0]["currentValue"], "qwen3.8-177b-polystrata")

    def test_develop_integration_branch_lifecycle_leaves_master_untouched(self) -> None:
        import harness_config as hc

        self.assertTrue(hc.is_integration_branch("master"))
        self.assertTrue(hc.is_integration_branch("main"))
        self.assertTrue(hc.is_integration_branch("develop/qwn38fn_glm53"))
        self.assertFalse(hc.is_integration_branch("develop/"))
        self.assertFalse(hc.is_integration_branch("task/20261220040500"))

        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            master_sha_before = subprocess.run(
                ["git", "rev-parse", "master"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

            dev_branch = "develop/qwn38fn_glm53"
            subprocess.run(["git", "checkout", "-b", dev_branch], cwd=str(repo), check=True, capture_output=True)

            # 1. Dispatcher accepts develop/* as a clean integration branch
            snap = al.inspect_queue(repo)
            self.assertEqual(snap.branch, dev_branch)
            picked, mode, err = al.select_next_task(snap)
            self.assertIsNone(err)
            self.assertEqual(mode, "claim")
            self.assertIsNotNone(picked)
            assert picked is not None
            tid = picked.task_id

            # 2. task-cli claim auto-detects develop/* and persists branch.task/<id>.baseBranch
            ok, out = al._claim_task_via_cli(repo, tid, base_branch=dev_branch)
            self.assertTrue(ok, msg=out)
            self.assertEqual(al.current_git_branch(repo), f"task/{tid}")
            self.assertEqual(hc.resolve_default_base_branch(repo), dev_branch)

            # 3. task-cli block returns cleanly to develop/* (not master)
            cli = repo / "scripts" / "task-cli.py"
            blk = subprocess.run(
                [sys.executable, "-B", str(cli), "--repo-root", str(repo), "block", tid, "--blocker", "TEST_PAUSE"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(blk.returncode, 0, msg=blk.stdout + blk.stderr)
            self.assertEqual(al.current_git_branch(repo), dev_branch)

            # 4. master stayed 100% untouched
            master_sha_after = subprocess.run(
                ["git", "rev-parse", "master"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(master_sha_before, master_sha_after)

    def test_welcome_includes_vram_tip_and_live_leak_warning(self) -> None:
        # 1. Pure formatter catches dwm leak, browser VRAM, and LLM PCIe spillover
        warn = acp_mod.format_vram_leak_warning(
            [
                {"name": "dwm", "pid": 2308, "dedicated_gb": 4.38, "shared_gb": 0.0},
                {"name": "firefox", "pid": 41400, "dedicated_gb": 1.00, "shared_gb": 0.18},
                {"name": "strata-poly", "pid": 63856, "dedicated_gb": 29.31, "shared_gb": 2.47},
            ]
        )
        self.assertIn("dwm.exe", warn)
        self.assertIn("4.38 GB", warn)
        self.assertIn("firefox.exe", warn)
        self.assertIn("PCIe spillover", warn)
        self.assertIn("Win+Ctrl+Shift+B", warn)

        # Clean system produces no alert
        clean = acp_mod.format_vram_leak_warning(
            [
                {"name": "dwm", "pid": 100, "dedicated_gb": 0.25, "shared_gb": 0.0},
                {"name": "strata-poly", "pid": 200, "dedicated_gb": 27.4, "shared_gb": 0.1},
            ]
        )
        self.assertEqual(clean, "")

        # 2. session/new welcome always includes the static VRAM tip and emits live probe warnings
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_repo(Path(td))
            out = io.StringIO()
            server = acp_mod.AcpDispatcherServer(
                default_root=repo,
                probe_server_url="",
                vram_probe=lambda: warn,
                stdout=out,
            )
            server.dispatch_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(repo)}})

            deadline = time.time() + 5
            text_all = ""
            while time.time() < deadline:
                msgs = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
                text_all = "".join(
                    m["params"]["update"]["content"]["text"]
                    for m in msgs
                    if m.get("method") == "session/update"
                    and m["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
                )
                if "GPU VRAM Leak / Spillover Warning" in text_all:
                    break
                time.sleep(0.02)

            self.assertIn("Win+Ctrl+Shift+B", text_all)
            self.assertIn("GPU VRAM Leak / Spillover Warning", text_all)


if __name__ == "__main__":
    unittest.main()
