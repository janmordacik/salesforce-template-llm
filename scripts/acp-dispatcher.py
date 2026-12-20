#!/usr/bin/env python3
"""Project Dispatcher — deterministic ACP v1 server for JetBrains Air / ACP clients.

Exposes the technology-neutral `scripts/agent_loop.py` queue runner as a standard
Agent Client Protocol (ACP v1, JSON-RPC 2.0 NDJSON over stdin/stdout) agent server:
  - 0 LLM tokens and 0 GPU/RAM overhead for queue orchestration.
  - Native model picker (`session/new` `models` + `configOptions`, `session/set_model`,
    `session/set_config_option`, and chat `/model` command) populated from
    `~/.qwen/settings.json` (preferring any currently loaded local server model).
  - Live `session/update` streaming (`plan`, `tool_call`, `tool_call_update`,
    `agent_message_chunk`) for each fresh single-task worker process.
  - Native cancellation (`session/cancel`) cleanly terminates the active worker tree.
  - Optional Phase-2 commentator URL (`--commentator-url`) forwarded to `agent_loop.py`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import threading
import uuid
from typing import Any, TextIO

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import agent_loop as al  # noqa: E402

TASK_ID_RE = re.compile(r"\b(\d{14})\b")
COUNT_RE = re.compile(r"\b(\d{1,2})\b")

AVAILABLE_COMMANDS = [
    {
        "name": "status",
        "description": "Show current branch, worker model, and task queue (ACTIVE / READY / BLOCKED / ESCALATED).",
        "input": {"hint": ""},
    },
    {
        "name": "model",
        "description": "List configured worker models or switch active model (e.g. /model 2 or /model qwen3.8-177b-polystrata).",
        "input": {"hint": "[number | model-id]"},
    },
    {
        "name": "run",
        "description": "Run READY tasks sequentially (one clean worker per task). Optional count (e.g. /run 3) or 14-digit task ID.",
        "input": {"hint": "[count | task-id]"},
    },
    {
        "name": "run-one",
        "description": "Claim and execute exactly one READY task (or resume the active task branch) in a fresh worker.",
        "input": {"hint": "[task-id]"},
    },
    {
        "name": "help",
        "description": "List Project Dispatcher commands and current READY queue.",
        "input": {"hint": ""},
    },
]


@dataclass
class DispatcherSession:
    session_id: str
    cwd: Path
    model_id: str
    available_models: list[dict[str, Any]] = field(default_factory=list)
    active_cancel: threading.Event | None = None
    active_thread: threading.Thread | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


def extract_prompt_text(params: dict[str, Any]) -> str:
    raw = params.get("prompt")
    if raw is None:
        raw = params.get("content")
    if raw is None:
        raw = params.get("text")
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        if isinstance(raw.get("text"), str):
            return raw["text"].strip()
        if isinstance(raw.get("content"), str):
            return raw["content"].strip()
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return "\n".join(p for p in parts if p.strip()).strip()
    return ""


def parse_dispatcher_command(text: str) -> dict[str, Any]:
    """Deterministically parse a user chat prompt into an unambiguous dispatcher command."""
    cleaned = (text or "").strip()
    if not cleaned:
        return {"action": "help"}
    first_line = cleaned.splitlines()[0].strip()
    body = first_line[1:].strip() if first_line.startswith("/") else first_line
    low = body.lower()

    if low in ("help", "?"):
        return {"action": "help"}

    if low == "status":
        return {"action": "status"}

    if low in ("model", "models"):
        return {"action": "model", "target": ""}
    if low.startswith("model ") or low.startswith("models "):
        parts = body.split(None, 1)
        target = parts[1].strip() if len(parts) > 1 else ""
        return {"action": "model", "target": target}

    if low in ("run-one", "run_one") or low.startswith("run-one ") or low.startswith("run_one "):
        task_match = TASK_ID_RE.search(first_line)
        return {
            "action": "run",
            "max_tasks": 1,
            "task_id": task_match.group(1) if task_match else None,
        }

    if low == "run" or low.startswith("run "):
        task_match = TASK_ID_RE.search(first_line)
        if task_match:
            return {"action": "run", "max_tasks": 1, "task_id": task_match.group(1)}
        role_match = re.search(r"--role\s+([a-z0-9_-]+)", low)
        role_filter = al.normalize_role(role_match.group(1)) if role_match else None
        count_match = COUNT_RE.search(low)
        max_tasks = max(1, min(20, int(count_match.group(1)))) if count_match else 10
        return {
            "action": "run",
            "max_tasks": max_tasks,
            "task_id": None,
            "role": role_filter,
        }

    # Bare 14-digit task ID runs that task directly.
    if re.fullmatch(r"\d{14}", low):
        return {"action": "run", "max_tasks": 1, "task_id": low}

    return {"action": "help", "unknown": first_line}


def _tool_kind(tool_name: str) -> str:
    low = (tool_name or "").lower()
    if any(tok in low for tok in ("shell", "bash", "exec", "run")):
        return "execute"
    if any(tok in low for tok in ("edit", "write", "replace")):
        return "edit"
    if any(tok in low for tok in ("grep", "glob", "search", "find", "list")):
        return "search"
    if any(tok in low for tok in ("read", "view")):
        return "read"
    return "other"


def _detect_dispatcher_rev(root: Path) -> str:
    """Capture the short git commit SHA of the dispatcher repo once at process startup."""
    try:
        import subprocess

        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
            check=False,
        )
        if proc.returncode == 0:
            rev = (proc.stdout or "").strip()
            if rev:
                return rev
    except Exception:
        pass
    return ""


_DISPATCHER_REV = _detect_dispatcher_rev(DEFAULT_ROOT)


import harness_config as hc  # noqa: E402

VRAM_HYGIENE_TIP = hc.VRAM_HYGIENE_TIP
format_vram_leak_warning = hc.format_vram_leak_warning
probe_windows_vram_warning = hc.probe_windows_vram_warning


def _format_help_text(snapshot: al.QueueSnapshot, model_id: str, unknown: str = "") -> str:
    prefix = f"Unrecognized command `{unknown}`.\n\n" if unknown else ""
    rev_tag = f"rev {_DISPATCHER_REV} — " if _DISPATCHER_REV else ""
    return (
        f"{prefix}**Project Dispatcher** ({rev_tag}deterministic 1-task-per-worker orchestrator)\n\n"
        "Available commands:\n"
        "- `run` (or `/run`) — run eligible READY tasks sequentially (fresh clean-context worker per task)\n"
        "- `run <N>` (e.g. `run 3`) — run up to `N` tasks\n"
        "- `run-one` (or `/run-one`) — run exactly 1 task\n"
        "- `run <task-id>` (or bare 14-digit `<task-id>`) — run one specific task\n"
        "- `run --role <role>` — run tasks filtered by role (e.g. `developer`, `reviewer`)\n"
        "- `model` / `model <number|id>` (or `/model`) — list or switch worker model (persisted across restarts)\n"
        "- `status` (or `/status`) — show branch, active model, and READY/ACTIVE/BLOCKED queue\n"
        "- `help` (or `/help`) — show this command reference\n"
        "- Use the **Stop** button anytime (`session/cancel`) to cleanly terminate the active worker.\n\n"
        f"{VRAM_HYGIENE_TIP}\n\n"
        + al.format_queue_status(snapshot, selected_model=model_id)
    )


class AcpDispatcherServer:
    def __init__(
        self,
        *,
        default_root: Path = DEFAULT_ROOT,
        default_model: str = "",
        auth_type: str = "openai",
        max_turns: int = al.DEFAULT_MAX_TURNS,
        max_wall_time: str = al.DEFAULT_MAX_WALL_TIME,
        max_tool_calls: int = al.DEFAULT_MAX_TOOL_CALLS,
        commentator_url: str = "",
        commentator_model: str = "",
        user_settings_path: Path | None = None,
        probe_server_url: str | None = None,
        worker_cmd_builder: al.WorkerCommandBuilder | None = None,
        vram_probe: Any = None,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
    ) -> None:
        self.default_root = default_root.resolve()
        self.default_model = default_model
        self.auth_type = auth_type
        self.max_turns = max_turns
        self.max_wall_time = max_wall_time
        self.max_tool_calls = max_tool_calls
        self.commentator_url = commentator_url
        self.commentator_model = commentator_model
        self.user_settings_path = user_settings_path
        self.probe_server_url = probe_server_url
        self.worker_cmd_builder = worker_cmd_builder
        self.vram_probe = vram_probe
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr
        self._write_lock = threading.Lock()
        self._sessions: dict[str, DispatcherSession] = {}

    def _send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False)
        with self._write_lock:
            self.stdout.write(line + "\n")
            self.stdout.flush()

    def _send_result(self, req_id: Any, result: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _send_error(self, req_id: Any, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def _send_update(self, session_id: str, update: dict[str, Any]) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": session_id, "update": update},
            }
        )

    def _send_text(self, session_id: str, text: str) -> None:
        if not text:
            return
        self._send_update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": text},
            },
        )

    def _send_thought(self, session_id: str, text: str) -> None:
        if not text:
            return
        self._send_update(
            session_id,
            {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": text},
            },
        )

    def _send_queue_plan(
        self,
        session_id: str,
        snapshot: al.QueueSnapshot,
        *,
        running_task_id: str = "",
        completed_ids: set[str] | None = None,
    ) -> None:
        done_ids = completed_ids or set()
        entries: list[dict[str, str]] = []
        for t in snapshot.active:
            status = "completed" if t.task_id in done_ids else "in_progress"
            entries.append(
                {
                    "content": f"{t.task_id} [{t.role}] — {t.title}",
                    "priority": "high",
                    "status": status,
                }
            )
        for t in snapshot.ready:
            if t.task_id in done_ids:
                status = "completed"
            elif t.task_id == running_task_id:
                status = "in_progress"
            else:
                status = "pending"
            entries.append(
                {
                    "content": f"{t.task_id} [{t.role}] — {t.title}",
                    "priority": "medium",
                    "status": status,
                }
            )
        if entries:
            self._send_update(session_id, {"sessionUpdate": "plan", "entries": entries})

    def _handle_initialize(self, req_id: Any, params: dict[str, Any]) -> None:
        proto = params.get("protocolVersion", 1)
        self._send_result(
            req_id,
            {
                "protocolVersion": proto if isinstance(proto, int) else 1,
                "agentInfo": {
                    "name": "project-dispatcher",
                    "title": "Project Dispatcher",
                    "version": "1.0.0",
                },
                "authMethods": [],
                "agentCapabilities": {
                    "loadSession": True,
                    "promptCapabilities": {
                        "image": False,
                        "audio": False,
                        "embeddedContext": False,
                    },
                    "sessionCapabilities": {
                        "resume": {},
                    },
                },
            },
        )

    @staticmethod
    def _dispatcher_state_path(cwd: Path) -> Path:
        return cwd / ".supervisor" / "dispatcher-state.json"

    @classmethod
    def _load_persisted_model(cls, cwd: Path) -> str:
        path = cls._dispatcher_state_path(cwd)
        if not path.is_file():
            return ""
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                return al.strip_model_provider_suffix(str(data.get("last_model_id") or ""))
        except (OSError, json.JSONDecodeError):
            pass
        return ""

    @classmethod
    def _save_persisted_model(cls, cwd: Path, model_id: str) -> None:
        if not model_id:
            return
        path = cls._dispatcher_state_path(cwd)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "last_model_id": model_id,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _create_or_restore_session(
        self,
        params: dict[str, Any],
        *,
        requested_sid: str = "",
    ) -> tuple[DispatcherSession, list[dict[str, Any]]]:
        raw_cwd = str(params.get("cwd") or "").strip()
        cwd = Path(raw_cwd).resolve() if raw_cwd and Path(raw_cwd).is_dir() else self.default_root
        persisted_model = self._load_persisted_model(cwd)
        models, auto_default = al.discover_available_models(
            user_settings_path=self.user_settings_path,
            probe_server_url=self.probe_server_url,
            preferred_model=persisted_model,
        )
        acp_models = [
            {
                "modelId": m["id"],
                "name": m["name"],
                "description": m.get("baseUrl") or None,
            }
            for m in models
        ]
        sid = requested_sid or str(uuid.uuid4())
        existing = self._sessions.get(sid)
        chosen = (
            (existing.model_id if existing and existing.model_id else "")
            or self.default_model
            or auto_default
        )
        session = DispatcherSession(
            session_id=sid,
            cwd=cwd,
            model_id=chosen,
            available_models=acp_models,
        )
        self._sessions[sid] = session
        return session, acp_models

    def _start_vram_leak_check(self, session_id: str) -> None:
        probe = self.vram_probe
        if probe is None:
            if self.probe_server_url == "" or sys.platform != "win32":
                return
            probe = probe_windows_vram_warning

        def _worker() -> None:
            try:
                warning = str(probe() or "").strip()
                if warning:
                    self._send_text(session_id, "\n" + warning + "\n")
            except Exception:
                pass

        t = threading.Thread(target=_worker, name=f"vram-probe-{session_id[:8]}", daemon=True)
        t.start()

    def _send_session_bootstrap_updates(
        self,
        session: DispatcherSession,
        *,
        send_welcome: bool = False,
    ) -> None:
        self._send_update(
            session.session_id,
            {
                "sessionUpdate": "available_commands_update",
                "availableCommands": AVAILABLE_COMMANDS,
            },
        )
        snap = al.inspect_queue(session.cwd)
        self._send_queue_plan(session.session_id, snap)
        if send_welcome:
            self._send_text(session.session_id, _format_help_text(snap, session.model_id) + "\n")
            self._start_vram_leak_check(session.session_id)

    @staticmethod
    def _build_config_options(session: DispatcherSession) -> list[dict[str, Any]]:
        if not session.available_models:
            return []
        current_id = session.model_id or session.available_models[0]["modelId"]
        options: list[dict[str, Any]] = []
        seen: set[str] = set()
        for m in session.available_models:
            mid = str(m.get("modelId") or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            opt: dict[str, Any] = {
                "value": mid,
                "name": str(m.get("name") or mid),
            }
            desc = str(m.get("description") or "").strip()
            if desc:
                opt["description"] = desc
            options.append(opt)
        if current_id and current_id not in seen:
            options.insert(0, {"value": current_id, "name": current_id})
        return [
            {
                "id": "model",
                "name": "Model",
                "description": "Worker model for queued tasks",
                "category": "model",
                "type": "select",
                "currentValue": current_id,
                "options": options,
            }
        ]

    def _refresh_session_models(self, session: DispatcherSession) -> list[dict[str, Any]]:
        models, _ = al.discover_available_models(
            user_settings_path=self.user_settings_path,
            probe_server_url="",
            preferred_model=session.model_id,
        )
        acp_models = [
            {
                "modelId": m["id"],
                "name": m["name"],
                "description": m.get("baseUrl") or None,
            }
            for m in models
        ]
        if acp_models:
            session.available_models = acp_models
        return session.available_models

    def _apply_model_selection(self, session: DispatcherSession, new_model: str) -> list[dict[str, Any]]:
        clean = al.strip_model_provider_suffix(new_model)
        session.model_id = clean
        self._save_persisted_model(session.cwd, clean)
        config_options = self._build_config_options(session)
        if config_options:
            self._send_update(
                session.session_id,
                {
                    "sessionUpdate": "config_option_update",
                    "configOptions": config_options,
                },
            )
        return config_options

    @staticmethod
    def _resolve_model_target(
        available_models: list[dict[str, Any]],
        target: str,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        raw = al.strip_model_provider_suffix((target or "").strip())
        if not raw:
            return None, []
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= len(available_models):
                return available_models[idx - 1], []
            return None, []
        low = raw.lower()
        for m in available_models:
            if str(m.get("modelId") or "").lower() == low:
                return m, []
        partial = [
            m
            for m in available_models
            if low in str(m.get("modelId") or "").lower()
            or low in str(m.get("name") or "").lower()
        ]
        if len(partial) == 1:
            return partial[0], []
        return None, partial

    @staticmethod
    def _format_models_list(session: DispatcherSession) -> str:
        lines = [
            f"**Active worker model:** `{session.model_id or '(none)'}`",
            "",
            "Configured models (`~/.qwen/settings.json`):",
        ]
        if not session.available_models:
            lines.append("- *(no models discovered)*")
        else:
            for idx, m in enumerate(session.available_models, start=1):
                mid = str(m.get("modelId") or "")
                name = str(m.get("name") or mid)
                url = str(m.get("description") or "").strip()
                marker = " **← active**" if mid == session.model_id else ""
                url_part = f" — `{url}`" if url else ""
                lines.append(f"{idx}. `{mid}` ({name}){url_part}{marker}")
        lines.append("")
        lines.append("Switch with `model <number>` or `model <id>` (e.g. `model 2` or `model qwen3.8-177b-polystrata`).")
        return "\n".join(lines)

    def _handle_session_new(self, req_id: Any, params: dict[str, Any]) -> None:
        session, acp_models = self._create_or_restore_session(params)
        result: dict[str, Any] = {"sessionId": session.session_id}
        if acp_models:
            result["models"] = {
                "currentModelId": session.model_id or acp_models[0]["modelId"],
                "availableModels": acp_models,
            }
            result["configOptions"] = self._build_config_options(session)
        self._send_result(req_id, result)
        self._send_session_bootstrap_updates(session, send_welcome=True)

    def _handle_session_restore(self, req_id: Any, params: dict[str, Any]) -> None:
        requested_sid = str(params.get("sessionId") or "").strip()
        if not requested_sid:
            self._send_error(req_id, -32602, "sessionId is required.")
            return
        session, acp_models = self._create_or_restore_session(params, requested_sid=requested_sid)
        result: dict[str, Any] = {}
        if acp_models:
            result["models"] = {
                "currentModelId": session.model_id or acp_models[0]["modelId"],
                "availableModels": acp_models,
            }
            result["configOptions"] = self._build_config_options(session)
        self._send_result(req_id, result)
        self._send_session_bootstrap_updates(session, send_welcome=False)

    def _handle_set_model(self, req_id: Any, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        session = self._sessions.get(sid)
        if session is None:
            self._send_error(req_id, -32602, f"Unknown sessionId: {sid}")
            return
        new_model = al.strip_model_provider_suffix(str(params.get("modelId") or ""))
        if not new_model:
            self._send_error(req_id, -32602, "modelId is required.")
            return
        self._apply_model_selection(session, new_model)
        self._send_result(req_id, {})

    def _handle_set_config_option(self, req_id: Any, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        session = self._sessions.get(sid)
        if session is None:
            self._send_error(req_id, -32602, f"Unknown sessionId: {sid}")
            return
        config_id = str(params.get("configId") or params.get("id") or "").strip()
        raw_val = params.get("value")
        val = al.strip_model_provider_suffix(str(raw_val or ""))
        if config_id == "model":
            if not val:
                self._send_error(req_id, -32602, "value is required for configId 'model'.")
                return
            config_options = self._apply_model_selection(session, val)
            self._send_result(req_id, {"configOptions": config_options})
            return
        self._send_result(req_id, {"configOptions": self._build_config_options(session)})

    def _handle_cancel(self, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        session = self._sessions.get(sid)
        if session is None:
            return
        with session.lock:
            if session.active_cancel is not None:
                session.active_cancel.set()

    def _run_prompt_worker(
        self,
        req_id: Any,
        session: DispatcherSession,
        command: dict[str, Any],
        cancel_event: threading.Event,
    ) -> None:
        sid = session.session_id
        completed_ids: set[str] = set()
        try:
            action = command.get("action")
            if action == "status":
                snap = al.inspect_queue(session.cwd)
                self._send_queue_plan(sid, snap)
                self._send_text(sid, al.format_queue_status(snap, selected_model=session.model_id) + "\n")
                self._send_result(req_id, {"stopReason": "end_turn"})
                return

            if action == "help":
                snap = al.inspect_queue(session.cwd)
                self._send_queue_plan(sid, snap)
                self._send_text(
                    sid,
                    _format_help_text(snap, session.model_id, unknown=str(command.get("unknown") or "")) + "\n",
                )
                self._send_result(req_id, {"stopReason": "end_turn"})
                return

            if action == "model":
                self._refresh_session_models(session)
                target = str(command.get("target") or "").strip()
                if not target:
                    self._send_text(sid, self._format_models_list(session) + "\n")
                    self._send_result(req_id, {"stopReason": "end_turn"})
                    return
                chosen, ambiguous = self._resolve_model_target(session.available_models, target)
                if chosen is not None:
                    mid = str(chosen["modelId"])
                    name = str(chosen.get("name") or mid)
                    url = str(chosen.get("description") or "").strip()
                    self._apply_model_selection(session, mid)
                    url_part = f" (`{url}`)" if url else ""
                    self._send_text(
                        sid,
                        f"Worker model switched to **`{mid}`** — {name}{url_part}.\n"
                        "Persisted to `.supervisor/dispatcher-state.json`.\n",
                    )
                elif ambiguous:
                    cand_lines = "\n".join(
                        f"- `{m['modelId']}` ({m['name']})" for m in ambiguous[:10]
                    )
                    self._send_text(
                        sid,
                        f"Ambiguous model `{target}` — matches multiple entries:\n{cand_lines}\n\n"
                        "Use the exact ID or run `model` to pick by number.\n",
                    )
                else:
                    self._send_text(
                        sid,
                        f"Model `{target}` not found in `~/.qwen/settings.json`.\n\n"
                        + self._format_models_list(session)
                        + "\n",
                    )
                self._send_result(req_id, {"stopReason": "end_turn"})
                return

            # action == "run"
            tool_seq = 0
            tool_id_map: dict[str, str] = {}
            tool_summary_map: dict[str, str] = {}

            def on_event(ev: dict[str, Any]) -> None:
                nonlocal tool_seq
                etype = ev.get("type")
                if etype == "queue_snapshot":
                    snap = al.inspect_queue(session.cwd)
                    self._send_queue_plan(sid, snap, completed_ids=completed_ids)
                elif etype == "task_claiming":
                    self._send_text(
                        sid,
                        f"\n### Claiming `{ev['task_id']}` [{ev['role']}] — {ev['title']}\n",
                    )
                elif etype == "vram_leak_warning":
                    msg = str(ev.get("message") or "").strip()
                    if msg:
                        self._send_text(sid, f"\n{msg}\n")
                elif etype == "task_start":
                    snap = al.inspect_queue(session.cwd)
                    self._send_queue_plan(
                        sid,
                        snap,
                        running_task_id=str(ev["task_id"]),
                        completed_ids=completed_ids,
                    )
                    self._send_text(
                        sid,
                        f"**Worker started:** task `{ev['task_id']}` | role `{ev['role']}` | "
                        f"model `{ev['model']}` | mode `{ev['mode']}` | log `{ev['log_file']}`\n",
                    )
                elif etype == "assistant_thought":
                    thought = str(ev.get("text") or "").strip()
                    if thought:
                        self._send_thought(sid, thought + "\n")
                elif etype == "assistant_text":
                    msg_text = str(ev.get("text") or "").strip()
                    if msg_text:
                        self._send_text(sid, f"\n{msg_text}\n")
                elif etype == "worker_notice":
                    notice = str(ev.get("text") or "").strip()
                    if notice:
                        self._send_text(sid, f"\n> **Worker notice:** {notice}\n")
                elif etype == "tool_use":
                    tool_seq += 1
                    raw_tid = str(ev.get("tool_id") or f"t-{tool_seq}")
                    acp_tid = f"{ev['task_id']}-{tool_seq}"
                    summary = str(ev.get("summary") or ev.get("tool_name") or "tool")
                    tool_id_map[raw_tid] = acp_tid
                    tool_summary_map[raw_tid] = summary
                    update_payload: dict[str, Any] = {
                        "sessionUpdate": "tool_call",
                        "toolCallId": acp_tid,
                        "title": f"[{ev['task_id']}] {summary}",
                        "kind": _tool_kind(str(ev.get("tool_name") or "")),
                        "status": "in_progress",
                    }
                    raw_input = ev.get("raw_input")
                    if isinstance(raw_input, dict) and raw_input:
                        update_payload["rawInput"] = raw_input
                    locations = ev.get("locations")
                    if isinstance(locations, list) and locations:
                        update_payload["locations"] = locations
                    self._send_update(sid, update_payload)
                elif etype == "tool_result":
                    raw_tid = str(ev.get("tool_id") or "")
                    acp_tid = tool_id_map.get(raw_tid)
                    is_err = bool(ev.get("is_error"))
                    output = str(ev.get("output") or ev.get("preview") or "")
                    if acp_tid:
                        update: dict[str, Any] = {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": acp_tid,
                            "status": "failed" if is_err else "completed",
                        }
                        if output:
                            update["content"] = [
                                {
                                    "type": "content",
                                    "content": {"type": "text", "text": output},
                                }
                            ]
                        self._send_update(sid, update)
                    if is_err and output:
                        err_lines = [ln.strip() for ln in output.splitlines() if ln.strip()][:4]
                        err_excerpt = " | ".join(err_lines)
                        if len(err_excerpt) > 360:
                            err_excerpt = err_excerpt[:357] + "..."
                        tool_label = tool_summary_map.get(raw_tid) or "tool"
                        self._send_text(sid, f"\n> **Tool error (`{tool_label}`):** {err_excerpt}\n")
                elif etype == "task_outcome":
                    tid = str(ev["task_id"])
                    if ev.get("outcome") in ("SUBMITTED", "BLOCKED"):
                        completed_ids.add(tid)
                    notices = ev.get("worker_notices")
                    notice_block = ""
                    if isinstance(notices, list) and notices:
                        notice_block = "Notice: `" + " | ".join(str(n) for n in notices[-2:]) + "`\n"
                    self._send_text(
                        sid,
                        f"\n**Task `{tid}` -> `{ev['outcome']}`** "
                        f"(state `{ev.get('task_state_after') or '?'}`, branch `{ev.get('branch_after') or '?'}`, "
                        f"time `{ev.get('duration_sec')}s`, turns `{ev.get('num_turns', 0)}`, "
                        f"tokens `{ev.get('input_tokens', 0)} in / {ev.get('output_tokens', 0)} out`, "
                        f"remaining READY: `{ev.get('remaining_ready', '?')}`)\n"
                        f"{notice_block}"
                        f"Log: `{ev.get('log_file') or '(none)'}`\n",
                    )
                    self._send_queue_plan(sid, al.inspect_queue(session.cwd), completed_ids=completed_ids)
                elif etype == "commentary":
                    self._send_text(sid, f"\n> {ev['text']}\n")
                elif etype in ("queue_error", "queue_halted"):
                    msg = ev.get("message") or ev.get("reason") or "Queue halted."
                    self._send_text(sid, f"\n**Halted:** {msg}\n")
                elif etype == "queue_empty":
                    self._send_text(sid, "\n**Queue complete:** 0 eligible READY tasks remain.\n")

            results = al.run_queue(
                session.cwd,
                max_tasks=int(command.get("max_tasks") or 10),
                target_task_id=command.get("task_id"),
                role_filter=command.get("role"),
                model=session.model_id,
                auth_type=self.auth_type,
                max_turns=self.max_turns,
                max_wall_time=self.max_wall_time,
                max_tool_calls=self.max_tool_calls,
                on_event=on_event,
                cancel_event=cancel_event,
                commentator_url=self.commentator_url,
                commentator_model=self.commentator_model,
                worker_cmd_builder=self.worker_cmd_builder,
            )

            if results:
                summary_rows = ", ".join(f"`{r.task_id}`={r.outcome}" for r in results)
                self._send_text(sid, f"\n---\n**Batch summary ({len(results)} run(s)):** {summary_rows}\n")

            stop_reason = "cancelled" if cancel_event.is_set() else "end_turn"
            self._send_result(req_id, {"stopReason": stop_reason})
        except Exception as exc:
            self._send_text(sid, f"\n**Dispatcher error:** {exc}\n")
            self._send_error(req_id, -32000, str(exc))
        finally:
            with session.lock:
                session.active_cancel = None
                session.active_thread = None

    def _trace(self, root: Path, event: dict[str, Any]) -> None:
        try:
            log_dir = root / ".supervisor" / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            entry = {
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                **event,
            }
            with (log_dir / "acp-dispatcher.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _handle_prompt(self, req_id: Any, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        session = self._sessions.get(sid)
        if session is None:
            self._send_error(req_id, -32602, f"Unknown sessionId: {sid}")
            return
        with session.lock:
            if session.active_thread is not None and session.active_thread.is_alive():
                self._send_error(req_id, -32001, "A dispatcher run is already active in this session.")
                return
            cancel_event = threading.Event()
            session.active_cancel = cancel_event
            prompt_text = extract_prompt_text(params)
            command = parse_dispatcher_command(prompt_text)
            self._trace(
                session.cwd,
                {
                    "method": "session/prompt",
                    "session_id": sid,
                    "prompt_preview": prompt_text[:120],
                    "parsed": command,
                    "model": session.model_id,
                },
            )
            worker = threading.Thread(
                target=self._run_prompt_worker,
                args=(req_id, session, command, cancel_event),
                daemon=True,
            )
            session.active_thread = worker
            worker.start()

    def dispatch_message(self, msg: dict[str, Any]) -> None:
        method = str(msg.get("method") or "")
        req_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        sid = str(params.get("sessionId") or "")
        trace_root = self._sessions[sid].cwd if sid in self._sessions else self.default_root
        if method and method != "session/prompt":
            self._trace(trace_root, {"method": method, "id": req_id, "param_keys": sorted(params.keys())})

        if method == "initialize":
            self._handle_initialize(req_id, params)
        elif method == "authenticate":
            self._send_result(req_id, {})
        elif method == "session/new":
            self._handle_session_new(req_id, params)
        elif method in ("session/load", "session/resume"):
            self._handle_session_restore(req_id, params)
        elif method in ("session/set_model", "session/setModel"):
            self._handle_set_model(req_id, params)
        elif method in ("session/set_config_option", "session/setConfigOption"):
            self._handle_set_config_option(req_id, params)
        elif method in (
            "session/set_mode",
            "session/setMode",
            "_session/delivery_fence",
        ):
            self._send_result(req_id, {})
        elif method == "session/prompt":
            self._handle_prompt(req_id, params)
        elif method == "session/cancel":
            self._handle_cancel(params)
        elif req_id is not None:
            self._send_error(req_id, -32601, f"Method not found: {method}")

    def serve_forever(self) -> int:
        try:
            for raw_line in self.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    self._send_error(None, -32700, f"Parse error: {exc}")
                    continue
                if isinstance(msg, dict):
                    self.dispatch_message(msg)
        finally:
            # Ensure any running worker subprocess is cancelled cleanly on EOF/shutdown.
            for session in list(self._sessions.values()):
                with session.lock:
                    if session.active_cancel is not None:
                        session.active_cancel.set()
                    t = session.active_thread
                if t is not None and t.is_alive():
                    t.join(timeout=5)
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Project Dispatcher — ACP v1 server for JetBrains Air.")
    parser.add_argument("--repo-root", default="", help="Default repository root when client omits cwd.")
    parser.add_argument("--model", default="", help="Default worker model ID.")
    parser.add_argument("--auth-type", default="openai", help="Worker auth type (default: openai).")
    parser.add_argument("--max-turns", type=int, default=al.DEFAULT_MAX_TURNS)
    parser.add_argument("--max-wall-time", default=al.DEFAULT_MAX_WALL_TIME)
    parser.add_argument("--max-tool-calls", type=int, default=al.DEFAULT_MAX_TOOL_CALLS)
    parser.add_argument("--commentator-url", default="", help="Optional Phase-2 commentator OpenAI-compatible URL.")
    parser.add_argument("--commentator-model", default="", help="Optional Phase-2 commentator model ID.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repo_root).resolve() if args.repo_root else DEFAULT_ROOT
    server = AcpDispatcherServer(
        default_root=root,
        default_model=args.model,
        auth_type=args.auth_type,
        max_turns=args.max_turns,
        max_wall_time=args.max_wall_time,
        max_tool_calls=args.max_tool_calls,
        commentator_url=args.commentator_url,
        commentator_model=args.commentator_model,
    )
    return server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
