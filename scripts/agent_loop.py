#!/usr/bin/env python3
"""Deterministic single-task / wave dispatcher (`Project Dispatcher`).

Manages task-queue execution completely outside the LLM context:
  - Inspects `tasks/active/` and `tasks/todo/` (`READY` / `IN_PROGRESS` / `BLOCKED` / `ESCALATED`).
  - Claims the next eligible `READY` root task via `scripts/task-cli.py claim` (0 LLM tokens),
    or resumes an active `task/<id>` branch.
  - Normalizes role names (`sf-developer` / `developer` -> `developer`) and resolves the
    matching skill file (`worker/skills/roles/<role>/SKILL.md` with backward-compatible
    `sf-<role>` fallback).
  - Spawns a fresh headless worker process (`qwen --output-format stream-json --approval-mode yolo`)
    with `HARNESS_SINGLE_TASK=1` so every task runs with a 100% clean context.
  - Streams structured events (`task_start`, `worker_init`, `tool_use`, `tool_result`,
    `assistant_text`, `worker_result`, `task_outcome`, optional `commentary`) to callers
    (CLI or `scripts/acp-dispatcher.py` for JetBrains Air) and logs full transcripts to
    `.tool-out/agent-<task>-YYYYMMDDHHMMSS.out` plus milestone rows to
    `.supervisor/ledger/agent-events.jsonl`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402
import task_run_tracker as trt  # noqa: E402

ROOT_TASK_FILENAME_RE = re.compile(
    r"^(?P<task_id>\d{14})-(?P<kind>bugfix|feature|improvement|research)-(?P<parent>ROOT|\d{14})-(?P<slug>.+)\.md$"
)
CHILD_TASK_FILENAME_RE = re.compile(
    r"^(?P<task_id>\d{14}-\d{2})-(?P<kind>bugfix|feature|improvement|research)-(?P<parent>\d{14}(?:-\d{2})?)-(?P<slug>.+)\.md$"
)
TASK_BRANCH_RE = re.compile(r"^task/(\d{14})$")
HEADER_FIELD_RE = re.compile(r"^- ([a-z_]+):\s*(.*?)\s*$", re.MULTILINE)
TITLE_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)

ROLE_PREFIX_RE = re.compile(r"^sf-", re.IGNORECASE)
DEFAULT_EXCLUDED_ROLES = frozenset({"admin", "senior-reviewer"})
DEFAULT_MAX_TURNS = 100
DEFAULT_MAX_WALL_TIME = "30m"
DEFAULT_MAX_TOOL_CALLS = 220
MAX_RETAINED_AGENT_LOGS = 50
POST_RESULT_EXIT_GRACE_SEC = 5.0


@dataclass(frozen=True)
class TaskInfo:
    task_id: str
    path: Path
    rel_path: str
    queue: str  # "active" | "todo" | "done"
    state: str
    raw_role: str
    role: str  # canonical prefix-free role, e.g. "developer"
    title: str
    branch: str = ""
    blocker: str = ""
    parent: str = ""
    is_child: bool = False


@dataclass(frozen=True)
class QueueSnapshot:
    branch: str
    dirty_count: int
    active: list[TaskInfo]
    ready: list[TaskInfo]
    blocked: list[TaskInfo]
    escalated: list[TaskInfo]
    open_children_by_root: dict[str, list[TaskInfo]] = field(default_factory=dict)


@dataclass
class TaskRunResult:
    task_id: str
    role: str
    model: str
    outcome: str  # SUBMITTED | BLOCKED | ESCALATED | INCOMPLETE | CANCELLED | FAILED | CLAIM_FAILED
    exit_code: int
    duration_sec: float
    branch_after: str
    task_state_after: str
    log_rel_path: str
    session_id: str = ""
    num_turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    summary: str = ""
    error: str = ""


EventCallback = Callable[[dict[str, Any]], None]
WorkerCommandBuilder = Callable[[TaskInfo, str, str, Path], list[str]]


def normalize_role(raw_role: str) -> str:
    """Return canonical technology-neutral role name (strips legacy `sf-` prefix)."""
    cleaned = (raw_role or "").strip().lower()
    if not cleaned:
        return "developer"
    return ROLE_PREFIX_RE.sub("", cleaned)


def resolve_role_skill_path(root: Path, raw_role: str) -> Path | None:
    """Locate a role skill file, preferring prefix-free role directories with `sf-*` fallback."""
    canonical = normalize_role(raw_role)
    raw_clean = (raw_role or "").strip().lower()
    candidates: list[str] = []
    for name in (canonical, raw_clean, f"sf-{canonical}"):
        if name and name not in candidates:
            candidates.append(name)
    roles_dir = root / "worker" / "skills" / "roles"
    for name in candidates:
        skill = roles_dir / name / "SKILL.md"
        if skill.is_file():
            return skill
    return None


def strip_model_provider_suffix(model_id: str) -> str:
    """Strip ACP provider suffix like `(openai)` from a model identifier."""
    text = (model_id or "").strip()
    if text.endswith(")") and "(" in text:
        base, _paren = text.rsplit("(", 1)
        if base.strip():
            return base.strip()
    return text


def discover_available_models(
    user_settings_path: Path | None = None,
    probe_server_url: str | None = None,
    preferred_model: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """Read configured models from `~/.qwen/settings.json` and prefer loaded server model, then preferred_model, then first."""
    settings_path = user_settings_path or (Path.home() / ".qwen" / "settings.json")
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    first_base_url = ""

    if settings_path.is_file():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            data = {}
        providers = data.get("modelProviders") if isinstance(data, dict) else None
        if isinstance(providers, dict):
            for auth_type, entries in providers.items():
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    mid = str(item.get("id") or "").strip()
                    if not mid or mid in seen:
                        continue
                    seen.add(mid)
                    base_url = str(item.get("baseUrl") or "").strip()
                    if base_url and not first_base_url:
                        first_base_url = base_url
                    models.append(
                        {
                            "id": mid,
                            "name": str(item.get("name") or mid),
                            "authType": str(auth_type),
                            "baseUrl": base_url,
                            "envKey": str(item.get("envKey") or "OPENAI_API_KEY"),
                        }
                    )

    loaded_model = ""
    target_url = probe_server_url if probe_server_url is not None else first_base_url
    if target_url:
        loaded_model = probe_loaded_server_model(target_url)

    clean_pref = strip_model_provider_suffix(preferred_model)
    default_model = loaded_model
    if not default_model and clean_pref and clean_pref in seen:
        default_model = clean_pref
    if not default_model and models:
        default_model = models[0]["id"]
    elif loaded_model and loaded_model not in seen:
        models.insert(
            0,
            {
                "id": loaded_model,
                "name": loaded_model,
                "authType": "openai",
                "baseUrl": target_url,
                "envKey": "OPENAI_API_KEY",
            },
        )
    return models, default_model


def probe_loaded_server_model(base_url: str, timeout: float = 1.5) -> str:
    """Return the currently loaded model ID from an OpenAI-compatible router (e.g. llama-server), if any."""
    url = base_url.rstrip("/")
    if not url.endswith("/models"):
        url = f"{url}/models"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        items = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                status = item.get("status")
                status_val = status.get("value") if isinstance(status, dict) else status
                if str(status_val or "").lower() == "loaded":
                    return str(item.get("id") or "").strip()
            if len(items) == 1 and isinstance(items[0], dict):
                return str(items[0].get("id") or "").strip()
    except Exception:
        return ""
    return ""


def check_inference_server_reachable(base_url: str, timeout: float = 2.0) -> tuple[bool, str]:
    """Verify the OpenAI-compatible inference server responds before claiming a task."""
    url = base_url.rstrip("/")
    if not url:
        return True, ""
    if not url.endswith("/models"):
        url = f"{url}/models"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 500:
                return False, f"HTTP {resp.status} from {url}"
        return True, ""
    except Exception as exc:
        return False, f"{exc}"


def _run_git(root: Path, args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def current_git_branch(root: Path) -> str:
    rc, out, _ = _run_git(root, ["branch", "--show-current"])
    return out.strip() if rc == 0 else ""


def git_dirty_count(root: Path) -> int:
    rc, out, _ = _run_git(root, ["status", "--porcelain"])
    if rc != 0:
        return 0
    return sum(1 for line in out.splitlines() if line.strip())


def parse_task_file(path: Path, root: Path, queue: str) -> TaskInfo | None:
    root_match = ROOT_TASK_FILENAME_RE.match(path.name)
    child_match = CHILD_TASK_FILENAME_RE.match(path.name) if not root_match else None
    match = root_match or child_match
    if not match:
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    header = re.split(r"^##\s", text, maxsplit=1, flags=re.MULTILINE)[0]
    fields = {m.group(1): m.group(2).strip() for m in HEADER_FIELD_RE.finditer(header)}
    title_match = TITLE_RE.search(header)
    title = title_match.group(1).strip() if title_match else path.stem
    raw_role = fields.get("role", "developer")
    try:
        rel_path = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel_path = path.as_posix()
    return TaskInfo(
        task_id=match.group("task_id"),
        path=path,
        rel_path=rel_path,
        queue=queue,
        state=fields.get("state", ""),
        raw_role=raw_role,
        role=normalize_role(raw_role),
        title=title,
        branch=fields.get("branch", ""),
        blocker=fields.get("blocker", ""),
        parent=fields.get("parent", match.group("parent")),
        is_child=bool(child_match),
    )


def inspect_queue(root: Path, ledger_dir: Path | None = None) -> QueueSnapshot:
    branch = current_git_branch(root)
    dirty = git_dirty_count(root)
    active: list[TaskInfo] = []
    ready: list[TaskInfo] = []
    blocked: list[TaskInfo] = []
    escalated: list[TaskInfo] = []
    open_children: dict[str, list[TaskInfo]] = {}

    for queue in ("active", "todo"):
        qdir = root / "tasks" / queue
        if not qdir.is_dir():
            continue
        for path in sorted(qdir.glob("*.md")):
            info = parse_task_file(path, root, queue)
            if not info:
                continue
            if info.is_child:
                root_id = info.task_id.split("-", 1)[0]
                if info.state in ("READY", "IN_PROGRESS", "BLOCKED"):
                    open_children.setdefault(root_id, []).append(info)
                continue
            if queue == "active":
                if info.state == "ESCALATED" or trt.is_task_auto_blocked(info.task_id, ledger_dir=ledger_dir):
                    escalated.append(info)
                else:
                    active.append(info)
            elif queue == "todo":
                if info.state == "READY":
                    ready.append(info)
                elif info.state == "BLOCKED":
                    blocked.append(info)

    return QueueSnapshot(
        branch=branch,
        dirty_count=dirty,
        active=sorted(active, key=lambda t: t.task_id),
        ready=sorted(ready, key=lambda t: t.task_id),
        blocked=sorted(blocked, key=lambda t: t.task_id),
        escalated=sorted(escalated, key=lambda t: t.task_id),
        open_children_by_root=open_children,
    )


def format_queue_status(snapshot: QueueSnapshot, selected_model: str = "") -> str:
    lines: list[str] = [
        f"Branch: `{snapshot.branch or '(unknown)'}`"
        + (f" ({snapshot.dirty_count} uncommitted change(s))" if snapshot.dirty_count else " (CLEAN)")
    ]
    if selected_model:
        lines.append(f"Worker model: `{selected_model}`")
    lines.append(f"ACTIVE ({len(snapshot.active)}):")
    for t in snapshot.active:
        child_cnt = len(snapshot.open_children_by_root.get(t.task_id, []))
        child_note = f" | open subtasks: {child_cnt}" if child_cnt else ""
        lines.append(f"  - `{t.task_id}` [{t.role}] ({t.state}) — {t.title}{child_note}")
    lines.append(f"READY ({len(snapshot.ready)}):")
    for t in snapshot.ready:
        lines.append(f"  - `{t.task_id}` [{t.role}] — {t.title}")
    lines.append(f"BLOCKED ({len(snapshot.blocked)}) | ESCALATED ({len(snapshot.escalated)})")
    if snapshot.escalated:
        for t in snapshot.escalated:
            lines.append(f"  - ESCALATED `{t.task_id}` [{t.role}] — {t.title}")
    return "\n".join(lines)


def _is_role_eligible(task: TaskInfo, role_filter: str | None) -> bool:
    if role_filter:
        return task.role == normalize_role(role_filter)
    return task.role not in DEFAULT_EXCLUDED_ROLES


def select_next_task(
    snapshot: QueueSnapshot,
    *,
    target_task_id: str | None = None,
    role_filter: str | None = None,
) -> tuple[TaskInfo | None, str, str | None]:
    """Return `(task, mode, error)` where mode is `'resume'`, `'claim'`, or `''`."""
    branch_match = TASK_BRANCH_RE.match(snapshot.branch or "")
    if branch_match:
        branch_task_id = branch_match.group(1)
        if target_task_id and target_task_id != branch_task_id:
            return (
                None,
                "",
                f"Repository is currently on active branch '{snapshot.branch}'; cannot switch to '{target_task_id}'. "
                "Finish or requeue the active task first.",
            )
        for t in snapshot.escalated:
            if t.task_id == branch_task_id:
                return (
                    None,
                    "",
                    f"Active task '{branch_task_id}' is ESCALATED/locked and requires reviewer intervention.",
                )
        for t in snapshot.active:
            if t.task_id == branch_task_id:
                return t, "resume", None
        return (
            None,
            "",
            f"Branch '{snapshot.branch}' has no active IN_PROGRESS root task record in tasks/active/.",
        )

    if not hc.is_integration_branch(snapshot.branch):
        return (
            None,
            "",
            f"Unsupported branch '{snapshot.branch}'. Switch to clean 'master', 'develop/<slug>', or an active 'task/<id>' before dispatching.",
        )

    if snapshot.dirty_count > 0:
        return (
            None,
            "",
            f"Working tree on '{snapshot.branch}' has {snapshot.dirty_count} uncommitted change(s). Clean it before dispatching.",
        )

    if target_task_id:
        for t in snapshot.ready:
            if t.task_id == target_task_id:
                return t, "claim", None
        return None, "", f"Task '{target_task_id}' is not READY in tasks/todo/."

    for t in snapshot.ready:
        if _is_role_eligible(t, role_filter):
            return t, "claim", None
    return None, "", None


def _claim_task_via_cli(root: Path, task_id: str, base_branch: str = "") -> tuple[bool, str]:
    cli = root / "scripts" / "task-cli.py"
    if not cli.is_file():
        return False, f"Missing task CLI script: {cli}"
    cmd = [sys.executable, "-B", str(cli), "--repo-root", str(root)]
    if base_branch:
        cmd.extend(["--base-branch", base_branch])
    cmd.extend(["claim", task_id])
    proc = subprocess.run(
        cmd,
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    return proc.returncode == 0, combined


def build_worker_system_prompt(task: TaskInfo, root: Path) -> str:
    skill_path = resolve_role_skill_path(root, task.raw_role)
    skill_rel = (
        skill_path.resolve().relative_to(root.resolve()).as_posix()
        if skill_path is not None
        else f"worker/skills/roles/{task.role}/SKILL.md"
    )
    return (
        "PROJECT DISPATCHER SINGLE-TASK CONTRACT:\n"
        f"- Assigned role: {task.role} (read `{skill_rel}` before acting).\n"
        f"- Assigned task: `{task.task_id}` on branch `task/{task.task_id}` (record: `{task.rel_path}`).\n"
        "- Work ONLY on this single task. Do NOT claim another task (`task:claim` is disabled in single-task mode).\n"
        "- Knowledge cards: read `knowledge/README.md` BEFORE opening any `KB-*` card. "
        "OK: `read_file(\"knowledge/README.md\")` then `read_file(\"knowledge/patterns/apex-layered-integration.md\")`; "
        "WRONG: `read_file(\"knowledge/KB-APEX-001.md\")`.\n"
        "- Harness CLI & log inspection (already in repo root; Windows cmd.exe — do not pipe to Unix `head`/`tail`/`grep`): "
        "OK: `npm run task:subtask-next`, `npm run out -- errors latest` (one subcommand per call); "
        "WRONG: `cd <repo> && ...`, `... | head -50`, piping/chaining multiple `npm run out` subcommands with `|`, `&&`, `;`, "
        "or reading `.tool-out/` directly.\n"
        f"- Finish with `npm run verify` then `npm run task:submit -- {task.task_id} --summary \"<what changed>\" "
        "--sources \"<refs>\" --traceability \"<req :: impl :: test>\"` (add `--test-changes \"<reason>\"` when modifying assertions in `allowed_test_edits`; "
        "`task:submit` stages and commits automatically — do not run manual `git add`; "
        f"use `npm run task:block -- {task.task_id} --blocker \"<reason>\"` on a genuine blocker).\n"
        f"- Immediately after `task:submit` or `task:block` returns to clean `{hc.resolve_default_base_branch(root)}`, output a concise factual summary "
        "and end your final line with `[END_TURN]` so Project Dispatcher can launch a fresh worker for the next task."
    )


def _latest_tool_out_file(root: Path, pattern: str) -> str:
    tool_out = root / ".tool-out"
    if not tool_out.is_dir():
        return ""
    matches = sorted(tool_out.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0].name if matches else ""


def build_resume_handoff(
    root: Path,
    task_id: str,
    previous_result: TaskRunResult | None = None,
) -> str:
    """Build a compact deterministic handoff block so a fresh successor worker resumes without guesswork."""
    lines: list[str] = ["RESUME HANDOFF (from workspace & previous run):"]

    if previous_result is not None:
        exit_note = " (budget/wall-time cap reached)" if previous_result.exit_code == 55 else ""
        lines.append(
            f"- Previous worker outcome: `{previous_result.outcome}` "
            f"(exit={previous_result.exit_code}{exit_note}, turns={previous_result.num_turns}, "
            f"duration={previous_result.duration_sec}s)"
        )
        if previous_result.error:
            err_preview = _extract_preview(previous_result.error, max_chars=200)
            if err_preview:
                lines.append(f"- Previous stderr preview: `{err_preview}`")

    # 1. Live git WIP on the task branch (bounded to 20 files, expand untracked dirs)
    rc, status_out, _ = _run_git(root, ["status", "--short", "-uall"])
    wip_lines = [ln.rstrip() for ln in status_out.splitlines() if ln.strip()] if rc == 0 else []
    if wip_lines:
        shown = wip_lines[:20]
        extra = f" (+{len(wip_lines) - 20} more)" if len(wip_lines) > 20 else ""
        lines.append(f"- Uncommitted WIP files ({len(wip_lines)}{extra}):")
        for item in shown:
            lines.append(f"  - `{item}`")
    else:
        lines.append("- Uncommitted WIP files: (none)")

    # 2. Child subtask state across done / active / todo
    child_rows: list[tuple[str, str, str]] = []
    for queue in ("done", "active", "todo"):
        qdir = root / "tasks" / queue
        if not qdir.is_dir():
            continue
        for path in sorted(qdir.glob(f"{task_id}-*.md")):
            info = parse_task_file(path, root, queue)
            if info and info.is_child:
                child_rows.append((info.task_id, info.state or queue, info.title))
    if child_rows:
        child_rows.sort(key=lambda r: r[0])
        lines.append(f"- Subtask progress ({len(child_rows)} child record(s)):")
        for cid, cstate, ctitle in child_rows[:12]:
            lines.append(f"  - `{cid}` [{cstate}] — {ctitle}")

    # 3. Latest spilled logs in .tool-out/ (inspectable via `npm run out`)
    prev_agent_log = (
        Path(previous_result.log_rel_path).name
        if previous_result is not None and previous_result.log_rel_path
        else _latest_tool_out_file(root, f"agent-{task_id}-*.out")
    )
    latest_verify = _latest_tool_out_file(root, "verify-*.out")
    if latest_verify:
        lines.append(
            f"- Latest verification log: `.tool-out/{latest_verify}` "
            f"(inspect via `npm run out -- errors {latest_verify}` or `sections {latest_verify}`)"
        )
    if prev_agent_log:
        lines.append(
            f"- Previous worker log: `.tool-out/{prev_agent_log}` "
            f"(inspect via `npm run out -- tail {prev_agent_log}`)"
        )

    lines.append("- Reuse existing valid WIP files on this branch; do NOT redo already-completed work from scratch.")
    return "\n".join(lines)


def build_worker_prompt(
    task: TaskInfo,
    root: Path,
    *,
    mode: str,
    has_open_children: bool,
    previous_result: TaskRunResult | None = None,
) -> str:
    skill_path = resolve_role_skill_path(root, task.raw_role)
    skill_rel = (
        skill_path.resolve().relative_to(root.resolve()).as_posix()
        if skill_path is not None
        else f"worker/skills/roles/{task.role}/SKILL.md"
    )
    action_verb = "Resume and complete" if mode == "resume" else "Execute and complete"
    subtask_step = (
        "This task already has open child subtasks — run `npm run task:subtask-next` first and process each child sequentially before submitting the root."
        if has_open_children
        else "If the task needs decomposition (or triggers verification auto-planning), follow the subtask workflow (`task:subtask-next` / `task:subtask-create-batch` / `task:subtask-done`)."
    )
    base_branch = hc.resolve_default_base_branch(root)
    base = (
        f"{action_verb} task `{task.task_id}` ({task.title}) in role `{task.role}`.\n"
        f"1. Read `{skill_rel}` and `{task.rel_path}` (plus linked specs/knowledge cards).\n"
        f"2. {subtask_step}\n"
        "3. Verify changes with `npm run verify` (10/10 PASS) and submit via `npm run task:submit` "
        "(or `npm run task:block` if blocked by missing/conflicting specification).\n"
        f"4. Stop immediately after returning to clean `{base_branch}` and end with `[END_TURN]`."
    )
    if mode == "resume":
        base += "\n\n" + build_resume_handoff(root, task.task_id, previous_result=previous_result)
    return base


def _unwrap_npm_cmd_shim(cmd_path: Path) -> list[str] | None:
    """Resolve an npm .cmd shim to [node.exe, cli-entry.js] so CreateProcessW bypasses cmd.exe.

    Passing multiline prompts or shell metacharacters through cmd.exe (.cmd) truncates or
    corrupts arguments on Windows; invoking node directly preserves argv losslessly.
    """
    parent = cmd_path.parent
    for rel in (
        Path("node_modules") / "@qwen-code" / "qwen-code" / "cli-entry.js",
        Path("node_modules") / "@qwen-code" / "qwen-code" / "cli.js",
    ):
        entry = parent / rel
        if entry.is_file():
            local_node = parent / "node.exe"
            node_bin = str(local_node) if local_node.is_file() else (shutil.which("node") or "")
            if node_bin:
                return [node_bin, str(entry)]
    return None


def resolve_qwen_executable() -> list[str]:
    for name in ("qwen.cmd", "qwen", "qwen.exe"):
        found = shutil.which(name)
        if found:
            if os.name == "nt" and found.lower().endswith((".cmd", ".bat")):
                unwrapped = _unwrap_npm_cmd_shim(Path(found))
                if unwrapped:
                    return unwrapped
            return [found]
    return ["qwen.cmd" if os.name == "nt" else "qwen"]


def _resolve_model_base_url(clean_model: str, user_settings_path: Path | None = None) -> str:
    env_url = os.environ.get("OPENAI_BASE_URL", "").strip()
    try:
        models, _ = discover_available_models(
            user_settings_path=user_settings_path,
            probe_server_url="",
        )
        for m in models:
            if strip_model_provider_suffix(str(m.get("id") or "")) == clean_model:
                url = str(m.get("baseUrl") or "").strip()
                if url:
                    return url
    except Exception:
        pass
    return env_url


def build_default_worker_command(
    task: TaskInfo,
    prompt: str,
    model: str,
    root: Path,
    *,
    auth_type: str = "openai",
    max_turns: int = DEFAULT_MAX_TURNS,
    max_wall_time: str = DEFAULT_MAX_WALL_TIME,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
) -> list[str]:
    cmd = resolve_qwen_executable()
    cmd.append(prompt)
    if auth_type:
        cmd.extend(["--auth-type", auth_type])
    clean_model = strip_model_provider_suffix(model)
    if clean_model:
        cmd.extend(["-m", clean_model])
    if auth_type == "openai":
        base_url = _resolve_model_base_url(clean_model)
        if base_url:
            cmd.extend(["--openai-base-url", base_url])
    cmd.extend(
        [
            "--approval-mode",
            "yolo",
            "--advisor",
            "off",
            "--output-format",
            "stream-json",
            "--max-session-turns",
            str(max(1, int(max_turns))),
            "--max-wall-time",
            str(max_wall_time),
            "--max-tool-calls",
            str(max(1, int(max_tool_calls))),
            "--append-system-prompt",
            build_worker_system_prompt(task, root),
        ]
    )
    return cmd


def _summarize_tool_input(tool_name: str, tool_input: dict[str, Any]) -> str:
    if not isinstance(tool_input, dict):
        return tool_name
    for key in ("command", "file_path", "path", "pattern", "query", "url"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            one_line = " ".join(val.strip().splitlines())
            if len(one_line) > 120:
                one_line = one_line[:117] + "..."
            return f"{tool_name}: {one_line}"
    return tool_name


def _extract_preview(text: str, max_chars: int = 240) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    # Prefer informative summary/error markers over npm banner lines.
    picked = ""
    for ln in lines:
        if ln.startswith(("[VERIFY-OUT]", "[TOOL-OUT]", "[OK]", "[AUTO-PLAN", "OK:", "FAIL", "ERROR", "[task-cli")):
            picked = ln
            break
    if not picked:
        for ln in lines:
            if not ln.startswith(">"):
                picked = ln
                break
    if not picked:
        picked = lines[0]
    return picked[: max_chars - 3] + "..." if len(picked) > max_chars else picked


def _format_tool_output(text: str, *, is_error: bool = False) -> str:
    """Format multi-line tool output for live console streaming while keeping payloads bounded."""
    raw_lines = [ln.rstrip() for ln in (text or "").splitlines()]
    # Drop leading empty lines and npm banner echo lines (`> pkg@ver ...`) when substantive lines follow.
    start_idx = 0
    while start_idx < len(raw_lines) and (
        not raw_lines[start_idx].strip() or raw_lines[start_idx].lstrip().startswith(">")
    ):
        start_idx += 1
    lines = raw_lines[start_idx:] if start_idx < len(raw_lines) else raw_lines
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""

    max_lines = 40 if is_error else 24
    max_chars = 2400 if is_error else 1200

    kept: list[str] = []
    total_chars = 0
    truncated_lines = 0
    for idx, ln in enumerate(lines):
        if len(kept) >= max_lines:
            truncated_lines = len(lines) - idx
            break
        remaining = max_chars - total_chars
        if remaining <= 0:
            truncated_lines = len(lines) - idx
            break
        if len(ln) > remaining:
            kept.append(ln[: max(0, remaining - 3)] + "...")
            truncated_lines = len(lines) - idx - 1
            break
        kept.append(ln)
        total_chars += len(ln) + 1

    if truncated_lines > 0:
        kept.append(f"... (truncated {truncated_lines} more line(s))")
    return "\n".join(kept)


def _extract_tool_locations(tool_input: dict[str, Any]) -> list[dict[str, str]]:
    if not isinstance(tool_input, dict):
        return []
    locations: list[dict[str, str]] = []
    seen: set[str] = set()
    for key in ("file_path", "path", "target_file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip() and val.strip() not in seen:
            seen.add(val.strip())
            locations.append({"path": val.strip()})
    return locations


def _sanitize_tool_input(tool_input: dict[str, Any], *, max_value_chars: int = 1200) -> dict[str, Any]:
    if not isinstance(tool_input, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key, val in tool_input.items():
        if isinstance(val, str) and len(val) > max_value_chars:
            cleaned[key] = val[: max_value_chars - 24] + f"... ({len(val)} chars total)"
        else:
            cleaned[key] = val
    return cleaned


_WORKER_NOISE_PREFIXES = (
    "INFO: Could not find files",
    "Team memory",
    "(node:",
    "> ",
)
_WORKER_NOTICE_MARKERS = (
    "reached max",
    "max session turns",
    "max wall time",
    "max tool calls",
    "error",
    "failed",
    "fatal",
    "aborted",
    "timed out",
    "terminated",
    "warning:",
)


def _is_worker_notice_line(line: str) -> bool:
    stripped = (line or "").strip()
    if not stripped or stripped.startswith("{"):
        return False
    if any(stripped.startswith(pref) for pref in _WORKER_NOISE_PREFIXES):
        return False
    low = stripped.lower()
    return any(marker in low for marker in _WORKER_NOTICE_MARKERS)


def _rotate_agent_logs(tool_out_dir: Path) -> None:
    try:
        files = sorted(tool_out_dir.glob("agent-*.out"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[MAX_RETAINED_AGENT_LOGS:]:
            try:
                stale.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _append_agent_event(root: Path, ledger_dir: Path | None, event: dict[str, Any]) -> None:
    target_dir = ledger_dir or (root / ".supervisor" / "ledger")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **event,
        }
        with (target_dir / "agent-events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                check=False,
            )
            return
        except Exception:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _request_optional_commentary(
    commentator_url: str,
    commentator_model: str,
    event: dict[str, Any],
    timeout: float = 6.0,
) -> str:
    """Optional Phase-2 hook: send a milestone JSON to a local RAM OpenAI-compatible server."""
    url = commentator_url.strip().rstrip("/")
    if not url:
        return ""
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    body = {
        "model": commentator_model or "default",
        "max_tokens": 120,
        "temperature": 0.4,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Summarize this software-task milestone in 1-2 concise sentences grounded strictly "
                    "in the supplied numbers and status. Never invent results."
                ),
            },
            {"role": "user", "content": json.dumps(event, ensure_ascii=False)},
        ],
    }
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = data.get("choices") if isinstance(data, dict) else None
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(msg, dict):
                return str(msg.get("content") or "").strip()
    except Exception:
        return ""
    return ""


def _classify_post_run_outcome(
    root: Path,
    task_id: str,
    *,
    cancelled: bool,
    exit_code: int,
    ledger_dir: Path | None,
) -> tuple[str, str, str]:
    """Inspect real repository/task state after worker exits: `(outcome, branch, task_state)`."""
    branch = current_git_branch(root)
    if cancelled:
        return "CANCELLED", branch, "IN_PROGRESS"

    if trt.is_task_auto_blocked(task_id, ledger_dir=ledger_dir):
        return "ESCALATED", branch, "ESCALATED"

    # Check tasks/done/ for PENDING_CHANGE or DONE (submitted!)
    done_dir = root / "tasks" / "done"
    if done_dir.is_dir():
        for path in done_dir.glob(f"{task_id}-*.md"):
            info = parse_task_file(path, root, "done")
            if info and info.state in ("PENDING_CHANGE", "DONE"):
                return "SUBMITTED", branch, info.state

    # Check tasks/todo/ for BLOCKED (blocked!)
    todo_dir = root / "tasks" / "todo"
    if todo_dir.is_dir():
        for path in todo_dir.glob(f"{task_id}-*.md"):
            info = parse_task_file(path, root, "todo")
            if info and info.state == "BLOCKED":
                return "BLOCKED", branch, info.state

    # Check tasks/active/
    active_dir = root / "tasks" / "active"
    if active_dir.is_dir():
        for path in active_dir.glob(f"{task_id}-*.md"):
            info = parse_task_file(path, root, "active")
            if info:
                if info.state == "ESCALATED":
                    return "ESCALATED", branch, info.state
                if info.state == "PENDING_CHANGE" and hc.is_integration_branch(branch):
                    return "SUBMITTED", branch, info.state
                if info.state == "BLOCKED" and hc.is_integration_branch(branch):
                    return "BLOCKED", branch, info.state
                if hc.is_integration_branch(branch):
                    # task-cli submit commits tasks/done/<name> (PENDING_CHANGE) on task/<id> while the integration
                    # branch keeps tasks/active/<name> (IN_PROGRESS) until reviewer accept; check the feature branch tip.
                    for rel_candidate in (
                        f"tasks/done/{path.name}",
                        info.rel_path,
                        f"tasks/todo/{path.name}",
                    ):
                        rc, show_out, _ = _run_git(root, ["show", f"task/{task_id}:{rel_candidate}"])
                        if rc != 0:
                            continue
                        state_m = re.search(r"^- state:\s*(\S+)\s*$", show_out, re.MULTILINE)
                        br_state = state_m.group(1) if state_m else ""
                        if br_state in ("PENDING_CHANGE", "DONE"):
                            return "SUBMITTED", branch, br_state
                        if br_state == "BLOCKED":
                            return "BLOCKED", branch, br_state
                return ("FAILED" if exit_code != 0 else "INCOMPLETE"), branch, info.state

    return ("FAILED" if exit_code != 0 else "INCOMPLETE"), branch, ""


def run_single_task(
    root: Path,
    task: TaskInfo,
    *,
    mode: str,
    model: str = "",
    auth_type: str = "openai",
    max_turns: int = DEFAULT_MAX_TURNS,
    max_wall_time: str = DEFAULT_MAX_WALL_TIME,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    on_event: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
    ledger_dir: Path | None = None,
    commentator_url: str = "",
    commentator_model: str = "",
    worker_cmd_builder: WorkerCommandBuilder | None = None,
    extra_env: dict[str, str] | None = None,
    previous_result: TaskRunResult | None = None,
) -> TaskRunResult:
    """Claim (if needed) and execute one task in a fresh headless worker process."""
    emit = on_event or (lambda _ev: None)
    started = time.monotonic()
    clean_model = strip_model_provider_suffix(model)

    def _broadcast(ev: dict[str, Any], persist: bool = False) -> None:
        emit(ev)
        if persist:
            _append_agent_event(root, ledger_dir, ev)

    if worker_cmd_builder is None and clean_model:
        base_url = _resolve_model_base_url(clean_model)
        if base_url:
            reachable, reach_err = check_inference_server_reachable(base_url)
            if not reachable:
                msg = (
                    f"Inference server unreachable at {base_url} ({reach_err}). "
                    "Start llama-server router before running (no task was claimed)."
                )
                res = TaskRunResult(
                    task_id=task.task_id,
                    role=task.role,
                    model=clean_model,
                    outcome="FAILED",
                    exit_code=1,
                    duration_sec=round(time.monotonic() - started, 2),
                    branch_after=current_git_branch(root),
                    task_state_after=task.state,
                    log_rel_path="",
                    error=msg,
                )
                _broadcast(
                    {
                        "type": "task_outcome",
                        "task_id": task.task_id,
                        "role": task.role,
                        "model": clean_model,
                        "outcome": res.outcome,
                        "error": msg,
                        "duration_sec": res.duration_sec,
                    },
                    persist=True,
                )
                return res

    if mode == "claim":
        claim_base = current_git_branch(root)
        _broadcast(
            {
                "type": "task_claiming",
                "task_id": task.task_id,
                "role": task.role,
                "title": task.title,
            },
            persist=True,
        )
        ok, claim_out = _claim_task_via_cli(
            root,
            task.task_id,
            base_branch=claim_base if hc.is_integration_branch(claim_base) else "",
        )
        if not ok:
            res = TaskRunResult(
                task_id=task.task_id,
                role=task.role,
                model=clean_model,
                outcome="CLAIM_FAILED",
                exit_code=1,
                duration_sec=round(time.monotonic() - started, 2),
                branch_after=current_git_branch(root),
                task_state_after=task.state,
                log_rel_path="",
                error=claim_out,
            )
            _broadcast(
                {
                    "type": "task_outcome",
                    "task_id": task.task_id,
                    "role": task.role,
                    "outcome": res.outcome,
                    "error": claim_out,
                    "duration_sec": res.duration_sec,
                },
                persist=True,
            )
            return res
        # Refresh task path now that it moved to tasks/active/
        post_claim = inspect_queue(root, ledger_dir=ledger_dir)
        for active_task in post_claim.active:
            if active_task.task_id == task.task_id:
                task = active_task
                break

    snapshot = inspect_queue(root, ledger_dir=ledger_dir)
    has_open_children = bool(snapshot.open_children_by_root.get(task.task_id))
    prompt = build_worker_prompt(
        task,
        root,
        mode=mode,
        has_open_children=has_open_children,
        previous_result=previous_result,
    )

    profile = hc.resolve_model_runtime_profile(clean_model, role=task.role)
    effective_wall_time = (max_wall_time or "").strip() or profile.max_wall_time
    if (
        effective_wall_time == DEFAULT_MAX_WALL_TIME
        and profile.tier == "slow-architect"
    ):
        effective_wall_time = profile.max_wall_time

    if worker_cmd_builder is not None:
        cmd = worker_cmd_builder(task, prompt, clean_model, root)
    else:
        cmd = build_default_worker_command(
            task,
            prompt,
            clean_model,
            root,
            auth_type=auth_type,
            max_turns=max_turns,
            max_wall_time=effective_wall_time,
            max_tool_calls=max_tool_calls,
        )

    tool_out_dir = root / ".tool-out"
    tool_out_dir.mkdir(parents=True, exist_ok=True)
    _rotate_agent_logs(tool_out_dir)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    log_path = tool_out_dir / f"agent-{task.task_id}-{stamp}.out"
    log_rel = log_path.relative_to(root).as_posix()

    if worker_cmd_builder is None and sys.platform == "win32":
        vram_warn = hc.probe_windows_vram_warning(timeout_sec=4.0)
        if vram_warn:
            _broadcast(
                {
                    "type": "vram_leak_warning",
                    "task_id": task.task_id,
                    "model": clean_model or "(default)",
                    "model_tier": profile.tier,
                    "message": vram_warn,
                },
                persist=True,
            )

    _broadcast(
        {
            "type": "task_start",
            "task_id": task.task_id,
            "role": task.role,
            "title": task.title,
            "mode": mode,
            "model": clean_model or "(default)",
            "model_tier": profile.tier,
            "max_wall_time": effective_wall_time,
            "soft_wall_time_sec": profile.soft_wall_time_sec,
            "branch": f"task/{task.task_id}",
            "log_file": log_rel,
        },
        persist=True,
    )

    env = os.environ.copy()
    env["HARNESS_SINGLE_TASK"] = "1"
    env["QWEN_CODE_SUPPRESS_YOLO_WARNING"] = "1"
    env["PYTHONUTF8"] = "1"
    if not env.get("QWEN_STREAM_MAX_LIFETIME_MS"):
        env["QWEN_STREAM_MAX_LIFETIME_MS"] = str(profile.stream_max_lifetime_ms)
    if not env.get("OPENAI_API_KEY"):
        env["OPENAI_API_KEY"] = "local"
    if extra_env:
        env.update(extra_env)

    session_id = ""
    num_turns = 0
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    assistant_turns = 0
    fallback_input_tokens = 0
    fallback_output_tokens = 0
    fallback_cache_read_tokens = 0
    final_summary = ""
    worker_notices: list[str] = []
    stderr_lines: list[str] = []
    cancelled = False
    saw_result = False
    result_is_error = False
    post_result_terminated = False
    last_activity_at = time.monotonic()
    soft_warned = False
    last_stall_warn_at = 0.0

    proc = subprocess.Popen(
        cmd,
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )

    def _stderr_drain() -> None:
        assert proc.stderr is not None
        for raw_err in proc.stderr:
            stderr_lines.append(raw_err.rstrip("\r\n"))

    stderr_thread = threading.Thread(target=_stderr_drain, daemon=True)
    stderr_thread.start()

    stop_watcher = threading.Event()

    def _cancel_watcher() -> None:
        nonlocal cancelled, soft_warned, last_stall_warn_at
        while not stop_watcher.is_set() and proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _terminate_process_tree(proc)
                return
            now = time.monotonic()
            elapsed = now - started
            idle_age = now - last_activity_at
            if not soft_warned and profile.soft_wall_time_sec > 0 and elapsed >= profile.soft_wall_time_sec:
                soft_warned = True
                _broadcast(
                    {
                        "type": "soft_limit_warning",
                        "task_id": task.task_id,
                        "role": task.role,
                        "model": clean_model or "(default)",
                        "model_tier": profile.tier,
                        "pid": proc.pid,
                        "elapsed_sec": round(elapsed, 1),
                        "idle_sec": round(idle_age, 1),
                        "assistant_turns": assistant_turns,
                        "log_file": log_rel,
                        "action": "inspect_log_before_cancel",
                    },
                    persist=True,
                )
            if (
                profile.stall_warning_sec > 0
                and idle_age >= profile.stall_warning_sec
                and (now - last_stall_warn_at) >= profile.stall_warning_sec
            ):
                last_stall_warn_at = now
                _broadcast(
                    {
                        "type": "worker_stall_warning",
                        "task_id": task.task_id,
                        "role": task.role,
                        "model": clean_model or "(default)",
                        "pid": proc.pid,
                        "elapsed_sec": round(elapsed, 1),
                        "idle_sec": round(idle_age, 1),
                        "assistant_turns": assistant_turns,
                        "log_file": log_rel,
                    },
                    persist=True,
                )
            stop_watcher.wait(0.15)

    watcher_thread = threading.Thread(target=_cancel_watcher, daemon=True)
    watcher_thread.start()

    try:
        assert proc.stdout is not None
        with log_path.open("w", encoding="utf-8") as log_fh:
            log_fh.write(
                f"=== PROJECT DISPATCHER RUN task={task.task_id} role={task.role} model={clean_model} mode={mode} ===\n"
            )
            for raw_line in proc.stdout:
                last_activity_at = time.monotonic()
                line = raw_line.rstrip("\r\n")
                log_fh.write(line + "\n")
                log_fh.flush()
                if not line.startswith("{"):
                    if _is_worker_notice_line(line):
                        notice = line.strip()[:400]
                        worker_notices.append(notice)
                        _broadcast(
                            {
                                "type": "worker_notice",
                                "task_id": task.task_id,
                                "text": notice,
                            }
                        )
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue

                ev_type = str(ev.get("type") or "")
                if ev_type == "system" and ev.get("subtype") == "init":
                    session_id = str(ev.get("session_id") or "")
                    actual_model = str(ev.get("model") or clean_model)
                    _broadcast(
                        {
                            "type": "worker_init",
                            "task_id": task.task_id,
                            "session_id": session_id,
                            "model": actual_model,
                        }
                    )
                elif ev_type == "assistant":
                    assistant_turns += 1
                    msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                    msg_usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                    if msg_usage:
                        fallback_input_tokens += int(msg_usage.get("input_tokens") or 0)
                        fallback_output_tokens += int(msg_usage.get("output_tokens") or 0)
                        fallback_cache_read_tokens += int(msg_usage.get("cache_read_input_tokens") or 0)
                    blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
                    for blk in blocks:
                        if not isinstance(blk, dict):
                            continue
                        btype = str(blk.get("type") or "")
                        if btype == "thinking":
                            thought_txt = str(blk.get("thinking") or blk.get("text") or "").strip()
                            if thought_txt:
                                _broadcast(
                                    {
                                        "type": "assistant_thought",
                                        "task_id": task.task_id,
                                        "text": thought_txt,
                                    }
                                )
                        elif btype == "tool_use":
                            tname = str(blk.get("name") or "tool")
                            tid = str(blk.get("id") or "")
                            tinput = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                            _broadcast(
                                {
                                    "type": "tool_use",
                                    "task_id": task.task_id,
                                    "tool_id": tid,
                                    "tool_name": tname,
                                    "summary": _summarize_tool_input(tname, tinput),
                                    "raw_input": _sanitize_tool_input(tinput),
                                    "locations": _extract_tool_locations(tinput),
                                }
                            )
                        elif btype == "text":
                            txt = str(blk.get("text") or "").strip()
                            if txt:
                                final_summary = txt
                                _broadcast(
                                    {
                                        "type": "assistant_text",
                                        "task_id": task.task_id,
                                        "text": txt,
                                    }
                                )
                elif ev_type == "user":
                    msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                    blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
                    for blk in blocks:
                        if not isinstance(blk, dict) or blk.get("type") != "tool_result":
                            continue
                        tid = str(blk.get("tool_use_id") or "")
                        is_err = bool(blk.get("is_error"))
                        raw_content = blk.get("content")
                        if isinstance(raw_content, list):
                            text_content = "\n".join(
                                str(item.get("text") or "") for item in raw_content if isinstance(item, dict)
                            )
                        else:
                            text_content = str(raw_content or "")
                        _broadcast(
                            {
                                "type": "tool_result",
                                "task_id": task.task_id,
                                "tool_id": tid,
                                "is_error": is_err,
                                "preview": _extract_preview(text_content),
                                "output": _format_tool_output(text_content, is_error=is_err),
                            }
                        )
                elif ev_type == "result":
                    saw_result = True
                    result_is_error = bool(ev.get("is_error"))
                    num_turns = int(ev.get("num_turns") or num_turns)
                    usage = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
                    input_tokens = int(usage.get("input_tokens") or 0)
                    output_tokens = int(usage.get("output_tokens") or 0)
                    cache_read_tokens = int(usage.get("cache_read_input_tokens") or 0)
                    if isinstance(ev.get("result"), str) and ev["result"].strip():
                        final_summary = ev["result"].strip()
                    _broadcast(
                        {
                            "type": "worker_result",
                            "task_id": task.task_id,
                            "subtype": str(ev.get("subtype") or ""),
                            "is_error": result_is_error,
                            "duration_ms": int(ev.get("duration_ms") or 0),
                            "num_turns": num_turns,
                            "input_tokens": input_tokens,
                            "output_tokens": output_tokens,
                            "cache_read_tokens": cache_read_tokens,
                        }
                    )
                    # Terminal stream-json event: stop blocking on proc.stdout so inherited
                    # child handles (e.g. MCP servers / Windows SleepUtil) cannot hang the loop.
                    break
            if stderr_lines:
                log_fh.write("\n=== STDERR ===\n" + "\n".join(stderr_lines) + "\n")
    finally:
        stop_watcher.set()
        if saw_result or cancelled:
            try:
                proc.wait(timeout=POST_RESULT_EXIT_GRACE_SEC)
            except subprocess.TimeoutExpired:
                post_result_terminated = saw_result and not cancelled
                _terminate_process_tree(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        else:
            proc.wait()
        stderr_thread.join(timeout=2)
        watcher_thread.join(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    if num_turns == 0 and assistant_turns > 0:
        num_turns = assistant_turns
    if input_tokens == 0 and fallback_input_tokens > 0:
        input_tokens = fallback_input_tokens
    if output_tokens == 0 and fallback_output_tokens > 0:
        output_tokens = fallback_output_tokens
    if cache_read_tokens == 0 and fallback_cache_read_tokens > 0:
        cache_read_tokens = fallback_cache_read_tokens

    exit_code = int(proc.returncode or 0)
    if post_result_terminated and not result_is_error:
        exit_code = 0
    if cancel_event is not None and cancel_event.is_set():
        cancelled = True

    outcome, branch_after, state_after = _classify_post_run_outcome(
        root,
        task.task_id,
        cancelled=cancelled,
        exit_code=exit_code,
        ledger_dir=ledger_dir,
    )
    duration_sec = round(time.monotonic() - started, 2)
    after_snapshot = inspect_queue(root, ledger_dir=ledger_dir)

    error_text = "\n".join(stderr_lines[-5:]) if outcome in ("FAILED", "CLAIM_FAILED") else ""
    if not error_text and worker_notices and outcome in ("INCOMPLETE", "FAILED", "ESCALATED"):
        error_text = "\n".join(worker_notices[-3:])

    result = TaskRunResult(
        task_id=task.task_id,
        role=task.role,
        model=clean_model,
        outcome=outcome,
        exit_code=exit_code,
        duration_sec=duration_sec,
        branch_after=branch_after,
        task_state_after=state_after,
        log_rel_path=log_rel,
        session_id=session_id,
        num_turns=num_turns,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        summary=final_summary,
        error=error_text,
    )

    outcome_event: dict[str, Any] = {
        "type": "task_outcome",
        "task_id": result.task_id,
        "role": result.role,
        "model": result.model,
        "outcome": result.outcome,
        "exit_code": result.exit_code,
        "duration_sec": result.duration_sec,
        "branch_after": result.branch_after,
        "task_state_after": result.task_state_after,
        "num_turns": result.num_turns,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cache_read_tokens": result.cache_read_tokens,
        "log_file": result.log_rel_path,
        "remaining_ready": len(after_snapshot.ready),
    }
    if worker_notices:
        outcome_event["worker_notices"] = worker_notices[-5:]
    if final_summary:
        outcome_event["final_summary"] = final_summary[:600]
    _broadcast(outcome_event, persist=True)

    if commentator_url:
        quip = _request_optional_commentary(commentator_url, commentator_model, outcome_event)
        if quip:
            _broadcast({"type": "commentary", "task_id": result.task_id, "text": quip}, persist=True)

    return result


def run_queue(
    root: Path,
    *,
    max_tasks: int = 10,
    target_task_id: str | None = None,
    role_filter: str | None = None,
    model: str = "",
    auth_type: str = "openai",
    max_turns: int = DEFAULT_MAX_TURNS,
    max_wall_time: str = DEFAULT_MAX_WALL_TIME,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    max_retries_per_task: int = 1,
    on_event: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
    ledger_dir: Path | None = None,
    commentator_url: str = "",
    commentator_model: str = "",
    worker_cmd_builder: WorkerCommandBuilder | None = None,
    extra_env: dict[str, str] | None = None,
) -> list[TaskRunResult]:
    """Run up to `max_tasks` tasks sequentially, spawning one clean worker process per task."""
    emit = on_event or (lambda _ev: None)
    results: list[TaskRunResult] = []
    attempts_by_task: dict[str, int] = {}
    last_result_by_task: dict[str, TaskRunResult] = {}
    effective_limit = 1 if target_task_id else max(1, int(max_tasks))
    completed_tasks = 0

    while completed_tasks < effective_limit:
        if cancel_event is not None and cancel_event.is_set():
            break

        snapshot = inspect_queue(root, ledger_dir=ledger_dir)
        emit(
            {
                "type": "queue_snapshot",
                "branch": snapshot.branch,
                "active": [t.task_id for t in snapshot.active],
                "ready": [{"id": t.task_id, "role": t.role, "title": t.title} for t in snapshot.ready],
                "blocked_count": len(snapshot.blocked),
                "escalated_count": len(snapshot.escalated),
            }
        )

        task, mode, err = select_next_task(
            snapshot,
            target_task_id=target_task_id,
            role_filter=role_filter,
        )
        if err:
            emit({"type": "queue_error", "message": err})
            break
        if task is None:
            emit({"type": "queue_empty", "remaining_ready": 0})
            break

        attempts = attempts_by_task.get(task.task_id, 0) + 1
        attempts_by_task[task.task_id] = attempts

        res = run_single_task(
            root,
            task,
            mode=mode,
            model=model,
            auth_type=auth_type,
            max_turns=max_turns,
            max_wall_time=max_wall_time,
            max_tool_calls=max_tool_calls,
            on_event=emit,
            cancel_event=cancel_event,
            ledger_dir=ledger_dir,
            commentator_url=commentator_url,
            commentator_model=commentator_model,
            worker_cmd_builder=worker_cmd_builder,
            extra_env=extra_env,
            previous_result=last_result_by_task.get(task.task_id),
        )
        results.append(res)
        last_result_by_task[task.task_id] = res

        if res.outcome in ("SUBMITTED", "BLOCKED"):
            completed_tasks += 1
            if target_task_id:
                break
            continue

        if res.outcome in ("CANCELLED", "ESCALATED", "CLAIM_FAILED"):
            break

        # INCOMPLETE or FAILED on task/<id>: allow at most `max_retries_per_task` fresh-context retry
        # so two-strike recovery / planning can run in a clean session, then stop safely.
        if attempts > max_retries_per_task:
            emit(
                {
                    "type": "queue_halted",
                    "task_id": task.task_id,
                    "reason": f"Task `{task.task_id}` did not complete after {attempts} fresh worker run(s) (outcome={res.outcome}).",
                }
            )
            break

    return results


def _cli_print_event(ev: dict[str, Any]) -> None:
    etype = ev.get("type")
    if etype == "task_claiming":
        print(f"[DISPATCH] Claiming {ev['task_id']} [{ev['role']}] — {ev['title']}", flush=True)
    elif etype == "vram_leak_warning":
        print(f"[VRAM-WARN] {ev.get('message') or ''}", flush=True)
    elif etype == "task_start":
        print(
            f"[DISPATCH] Starting fresh worker: task={ev['task_id']} role={ev['role']} "
            f"model={ev['model']} mode={ev['mode']} log={ev['log_file']}",
            flush=True,
        )
    elif etype == "assistant_text":
        txt = str(ev.get("text") or "").strip()
        if txt:
            print(f"[ASSISTANT] {txt}", flush=True)
    elif etype == "worker_notice":
        print(f"[NOTICE] {ev['text']}", flush=True)
    elif etype == "soft_limit_warning":
        print(
            f"[SOFT-LIMIT] task={ev['task_id']} role={ev['role']} model={ev['model']} "
            f"elapsed={ev['elapsed_sec']}s idle={ev['idle_sec']}s turns={ev['assistant_turns']} "
            f"pid={ev['pid']} log={ev['log_file']} (inspect log before cancelling)",
            flush=True,
        )
    elif etype == "worker_stall_warning":
        print(
            f"[STALL-WARN] task={ev['task_id']} role={ev['role']} model={ev['model']} "
            f"idle={ev['idle_sec']}s elapsed={ev['elapsed_sec']}s turns={ev['assistant_turns']} "
            f"pid={ev['pid']} log={ev['log_file']}",
            flush=True,
        )
    elif etype == "tool_use":
        print(f"  [tool] {ev['summary']}", flush=True)
    elif etype == "tool_result":
        tag = "ERR" if ev.get("is_error") else "ok"
        preview = ev.get("preview") or ""
        if preview:
            print(f"  [{tag}]  {preview}", flush=True)
    elif etype == "task_outcome":
        print(
            f"[RESULT] task={ev['task_id']} outcome={ev['outcome']} exit={ev.get('exit_code')} "
            f"time={ev.get('duration_sec')}s turns={ev.get('num_turns', 0)} "
            f"branch={ev.get('branch_after', '')} remaining_ready={ev.get('remaining_ready', '?')}",
            flush=True,
        )
    elif etype == "commentary":
        print(f"[COMMENTARY] {ev['text']}", flush=True)
    elif etype in ("queue_error", "queue_halted"):
        print(f"[HALT] {ev.get('message') or ev.get('reason')}", file=sys.stderr, flush=True)
    elif etype == "queue_empty":
        print("[DISPATCH] Queue empty: 0 eligible READY tasks remain.", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Project Dispatcher — deterministic single-task worker loop.")
    parser.add_argument("--repo-root", default="", help="Override repository root path.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show current branch and task queue.")

    p_run = sub.add_parser("run", help="Run READY tasks sequentially (one clean worker process per task).")
    p_run.add_argument("--max-tasks", type=int, default=10, help="Maximum number of tasks to complete (default: 10).")
    p_run.add_argument("--task-id", default="", help="Run one specific READY or active task ID.")
    p_run.add_argument("--role", default="", help="Optional role filter (e.g. developer, reviewer).")
    p_run.add_argument("--model", default="", help="Worker model ID (default: loaded server model or first configured).")
    p_run.add_argument("--auth-type", default="openai", help="Worker auth type (default: openai).")
    p_run.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS)
    p_run.add_argument("--max-wall-time", default=DEFAULT_MAX_WALL_TIME)
    p_run.add_argument("--max-tool-calls", type=int, default=DEFAULT_MAX_TOOL_CALLS)
    p_run.add_argument("--commentator-url", default="", help="Optional Phase-2 OpenAI-compatible commentator base URL.")
    p_run.add_argument("--commentator-model", default="", help="Optional Phase-2 commentator model ID.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repo_root).resolve() if args.repo_root else DEFAULT_ROOT

    if args.command == "status":
        _, default_model = discover_available_models()
        print(format_queue_status(inspect_queue(root), selected_model=default_model))
        return 0

    model = args.model
    if not model:
        _, model = discover_available_models()

    cancel_event = threading.Event()
    try:
        results = run_queue(
            root,
            max_tasks=args.max_tasks,
            target_task_id=args.task_id or None,
            role_filter=args.role or None,
            model=model,
            auth_type=args.auth_type,
            max_turns=args.max_turns,
            max_wall_time=args.max_wall_time,
            max_tool_calls=args.max_tool_calls,
            on_event=_cli_print_event,
            cancel_event=cancel_event,
            commentator_url=args.commentator_url,
            commentator_model=args.commentator_model,
        )
    except KeyboardInterrupt:
        cancel_event.set()
        print("[DISPATCH] Cancelled by user.", file=sys.stderr)
        return 130

    if not results:
        return 0
    bad = [r for r in results if r.outcome not in ("SUBMITTED", "BLOCKED")]
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
