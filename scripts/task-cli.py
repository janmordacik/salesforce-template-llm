#!/usr/bin/env python3
"""Deterministic Task Lifecycle & Branch CLI (Python 3 stdlib only).

Owns all task queue moves, branch isolation, dashboard sync (`tasks/ROOT.md`,
`KANBAN.md`, `STATUS.md`), and typed commits so local agents never juggle
`git mv`, global ops indexes, or `git commit --amend` manually.

Lifecycle:
  1. `claim <id>`   (on master)   : atomically moves todo -> active on master,
                                    updates dashboards, commits `[ops]` claim,
                                    and creates/checks out `task/<id>`.
  2. `block <id>`   (on task/<id>): marks BLOCKED + blocker in `tasks/active/`,
                                    commits WIP escalation on `task/<id>`,
                                    returns to clean `master`.
  3. `submit <id>`  (on task/<id>): runs `npm run verify`, records Completion
                                    Record with live session `[LEDGER EV-...]`
                                    tokens, commits `[code]`/`[docs]`/`[ops]`
                                    on `task/<id>`, returns to clean `master`.
  4. `accept <id>`  (on master)   : merges `task/<id>` -> master, moves active
                                    -> done, updates review/state & dashboards,
                                    unblocks met dependents, deletes branch.
  5. `requeue <id>` (on master)   : moves active -> todo as READY, optionally
                                    commits pre-authorized `allowed_test_edits`
                                    in HEAD on master.
  6. `status`       (any branch)  : read-only queue & branch summary.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402
import task_run_tracker as trt  # noqa: E402
import tool_ledger as tl  # noqa: E402

GLOBAL_OPS_FILES = (
    "ops/STATUS.md",
    "ops/KANBAN.md",
    "ops/STATS.md",
    "ops/JOURNAL.md",
    "tasks/ROOT.md",
)
STATE_RE = re.compile(r"^(- state:\s*)\S+(.*)$", re.MULTILINE)
REVIEW_RE = re.compile(r"^(- review:\s*)\S+(.*)$", re.MULTILINE)
BRANCH_RE = re.compile(r"^- branch:\s*.*$", re.MULTILINE)
BRANCH_VALUE_RE = re.compile(r"^- branch:\s*(\S+)\s*$", re.MULTILINE)
BLOCKER_RE = re.compile(r"^- blocker:\s*.*$", re.MULTILINE)
TEST_CHANGES_RE = re.compile(r"^- test_changes:\s*.*$", re.MULTILINE)
ALLOWED_TEST_EDITS_RE = re.compile(r"^- allowed_test_edits:\s*(.*)$", re.MULTILINE)
DEPENDS_ON_RE = re.compile(r"^- depends_on:\s*(.*)$", re.MULTILINE)
UPDATED_AT_RE = re.compile(r"^(- updated_at:\s*).*$", re.MULTILINE)
STATUS_STATE_RE = re.compile(r"^(- state:\s*).*$", re.MULTILINE)
CURRENT_TASK_RE = re.compile(r"^(- current_task:\s*).*$", re.MULTILINE)
TASK_ID_RE = re.compile(r"\b(\d{14}(?:-\d{2})?)\b")
ROOT_TASK_ID_RE = re.compile(r"^\d{14}$")
CHILD_TASK_ID_RE = re.compile(r"^(\d{14})-(\d{2})$")
TASK_FILENAME_RE = re.compile(r"^(?P<root>\d{14})(?:-(?P<sequence>\d{2}))?-(?:bugfix|feature|improvement|research)-")
SUBTASK_MAX_FAMILY_SIZE = 20
SUBTASK_HASH_LENGTH = 12
SUBTASK_CREATION_KEY_RE = re.compile(r"^- (?:creation_hash|creation_key):\s*([0-9a-f]{12,64})\s*$", re.MULTILINE)
SUBTASK_BATCH_KEY_RE = re.compile(r"^- (?:batch_hash|batch_key):\s*([0-9a-f]{12,64})\s*$", re.MULTILINE)
SUBTASK_BATCH_SIZE_RE = re.compile(r"^- batch_size:\s*(\d+)\s*$", re.MULTILINE)
SUBTASK_PLANNED_BY_RE = re.compile(r"^- planned_by:\s*(\d{14}-\d{2})\s*$", re.MULTILINE)
SUBTASK_KIND_HEADER_RE = re.compile(r"^- subtask_kind:\s*(\S+)\s*$", re.MULTILINE)
SUBTASK_PLAN_TRIGGER_RE = re.compile(r"^- plan_trigger:\s*(\S+)\s*$", re.MULTILINE)
PARENT_HEADER_RE = re.compile(r"^- parent:\s*(\S+)\s*$", re.MULTILINE)
TASK_STATE_HEADER_RE = re.compile(r"^- state:\s*(\S+)\s*$", re.MULTILINE)
TASK_TYPE_HEADER_RE = re.compile(r"^- type:\s*(\S+)\s*$", re.MULTILINE)
TASK_ROLE_HEADER_RE = re.compile(r"^- role:\s*(\S+)\s*$", re.MULTILINE)
TASK_ESTIMATED_TOTAL_LINES_RE = re.compile(r"^- estimated_total_lines:\s*(\d+)\s*$", re.MULTILINE)
SAFE_TASK_TEXT_RE = re.compile(r"^[^\x00-\x08\x0b\x0c\x0e-\x1f]+$")
TEST_FILE_RE = re.compile(
    r"(?:Test\.cls$|__tests__/.*\.(?:test|spec)\.[jt]sx?$|\.(?:test|spec)\.[jt]sx?$|(?:^|/)test/test_.*\.py$)",
    re.IGNORECASE,
)


def parse_allowed_test_edits(header: str) -> list[str]:
    m = ALLOWED_TEST_EDITS_RE.search(header)
    if not m:
        return []
    raw = m.group(1).strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    out: list[str] = []
    for item in raw.split(","):
        cleaned = item.strip().strip("\"'`").replace("\\", "/")
        if cleaned and cleaned.lower() not in ("none", "n/a", "[]"):
            out.append(cleaned)
    return out


def path_matches_allowed(rel_path: str, patterns: list[str]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    base = Path(norm).name
    for pat in patterns:
        p = pat.replace("\\", "/").lstrip("./")
        if norm.lower() == p.lower() or base.lower() == p.lower() or fnmatch.fnmatch(norm.lower(), p.lower()):
            return True
    return False


def now_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit {proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def git(
    root: Path,
    *args: str,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    if env is None:
        return run_cmd(["git", *args], cwd=root, check=check)
    return run_cmd(["git", *args], cwd=root, check=check, env=env)


def current_branch(root: Path) -> str:
    return git(root, "symbolic-ref", "--short", "HEAD", check=False).stdout.strip()


def status_porcelain(root: Path) -> list[str]:
    out = git(root, "status", "--porcelain").stdout
    return [line for line in out.splitlines() if line.strip()]


def changed_paths(root: Path) -> list[str]:
    """Return normalized repo-relative paths of all modified/staged/untracked files."""
    paths: set[str] = set()
    for args in (
        ("diff", "--name-only"),
        ("diff", "--cached", "--name-only"),
        ("ls-files", "--others", "--exclude-standard"),
    ):
        for line in git(root, *args).stdout.splitlines():
            p = line.strip().replace("\\", "/")
            if p:
                paths.add(p)
    return sorted(paths)


def split_header_body(text: str) -> tuple[str, str]:
    m = re.search(r"^##\s", text, flags=re.MULTILINE)
    if not m:
        return text, ""
    return text[: m.start()], text[m.start() :]


def task_id_from_filename(filename: str) -> str | None:
    match = TASK_FILENAME_RE.match(filename)
    if not match:
        return None
    root_id = match.group("root")
    sequence = match.group("sequence")
    return f"{root_id}-{sequence}" if sequence else root_id


def _cleanup_stale_task_temps(root: Path, root_id: str) -> None:
    temp_re = re.compile(r"^\.(.+\.md)\.\d+\.[0-9a-f]{8}\.tmp$")
    for queue in ("todo", "active", "done"):
        qdir = root / "tasks" / queue
        if not qdir.is_dir():
            continue
        for path in qdir.glob(".*.md.*.tmp"):
            match = temp_re.fullmatch(path.name)
            task_id = task_id_from_filename(match.group(1)) if match else None
            if task_id and root_task_id(task_id) == root_id:
                path.unlink(missing_ok=True)


def is_child_task_id(task_id: str) -> bool:
    return CHILD_TASK_ID_RE.fullmatch(task_id) is not None


def root_task_id(task_id: str) -> str | None:
    if ROOT_TASK_ID_RE.fullmatch(task_id):
        return task_id
    match = CHILD_TASK_ID_RE.fullmatch(task_id)
    return match.group(1) if match else None


def require_root_task_id(task_id: str, command: str) -> str:
    if not ROOT_TASK_ID_RE.fullmatch(task_id):
        raise RuntimeError(f"{command} accepts only a 14-digit root task ID; child IDs use subtask commands.")
    return task_id


def find_task_file(root: Path, task_id: str, queues: tuple[str, ...] = ("todo", "active", "done")) -> tuple[str, Path] | None:
    """Find an exact task ID; root IDs must not alias their suffixed children."""
    for q in queues:
        qdir = root / "tasks" / q
        if not qdir.exists():
            continue
        matches = sorted(path for path in qdir.glob("*.md") if task_id_from_filename(path.name) == task_id)
        if matches:
            return q, matches[0]
    return None


def _read_task_header(path: Path) -> tuple[str, str, str]:
    text = path.read_text(encoding="utf-8")
    header, _body = split_header_body(text)
    state = parse_header_field(header, TASK_STATE_HEADER_RE)
    parent = parse_header_field(header, PARENT_HEADER_RE)
    return text, state, parent


def task_family_files(root: Path, root_id: str) -> dict[str, tuple[str, Path, str, str, str]]:
    """Return exact family records as id -> (queue, path, text, state, parent)."""
    if not ROOT_TASK_ID_RE.fullmatch(root_id):
        raise RuntimeError(f"Invalid root task ID '{root_id}'.")
    family: dict[str, tuple[str, Path, str, str, str]] = {}
    for queue in ("todo", "active", "done"):
        qdir = root / "tasks" / queue
        if not qdir.is_dir():
            continue
        for path in sorted(qdir.glob("*.md")):
            task_id = task_id_from_filename(path.name)
            if not task_id or root_task_id(task_id) != root_id:
                continue
            if task_id in family:
                raise RuntimeError(f"DUPLICATE_TASK_ID: '{task_id}' exists in more than one task queue.")
            text, state, parent = _read_task_header(path)
            family[task_id] = (queue, path, text, state, parent)
    return family


def _recover_interrupted_subtask_moves(root: Path, root_id: str) -> None:
    """Finish the only safe cross-queue interruption: READY todo + matching active copy."""
    todo_dir = root / "tasks" / "todo"
    active_dir = root / "tasks" / "active"
    if not todo_dir.is_dir() or not active_dir.is_dir():
        return
    active_by_id = {
        task_id_from_filename(path.name): path
        for path in active_dir.glob("*.md")
        if task_id_from_filename(path.name)
    }
    for source in sorted(todo_dir.glob("*.md")):
        task_id = task_id_from_filename(source.name)
        if not task_id or root_task_id(task_id) != root_id or not is_child_task_id(task_id):
            continue
        destination = active_by_id.get(task_id)
        if destination is None:
            continue
        src_text, src_state, src_parent = _read_task_header(source)
        dst_text, dst_state, dst_parent = _read_task_header(destination)
        if (
            src_state == "READY"
            and dst_state == "IN_PROGRESS"
            and src_parent == dst_parent
            and _task_creation_key(src_text)
            and _task_creation_key(src_text) == _task_creation_key(dst_text)
        ):
            source.unlink()


def atomic_write_text(path: Path, text: str) -> None:
    """Replace one task file atomically so a stopped session never leaves a torn record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with temp.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def atomic_move_task(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise RuntimeError(f"Task destination already exists: {destination}")
    os.replace(source, destination)


def _require_subtask_branch(root: Path) -> str:
    branch_match = re.fullmatch(r"task/(\d{14})", current_branch(root))
    if not branch_match:
        raise RuntimeError("Subtask commands are allowed only on the assigned task/<14-digit-root-id> branch.")
    if root.resolve() != DEFAULT_ROOT.resolve():
        raise RuntimeError("Subtask commands cannot target an alternate --repo-root.")
    root_id = branch_match.group(1)
    if trt.is_task_auto_blocked(root_id, ledger_dir=root / ".supervisor" / "ledger"):
        state = trt.get_task_run_state(root_id, ledger_dir=root / ".supervisor" / "ledger")
        raise RuntimeError(f"{state.get('escalation_reason', 'TASK_HARD_STOP')}: reviewer action is required.")
    _cleanup_stale_task_temps(root, root_id)
    _recover_interrupted_subtask_moves(root, root_id)
    family = task_family_files(root, root_id)
    root_record = family.get(root_id)
    if not root_record or root_record[0] != "active" or root_record[3] != "IN_PROGRESS":
        raise RuntimeError(f"Root task {root_id} must remain IN_PROGRESS in tasks/active/.")
    root_branch = parse_header_field(split_header_body(root_record[2])[0], BRANCH_VALUE_RE)
    if root_branch != f"task/{root_id}":
        raise RuntimeError(f"Root task {root_id} branch field does not match the current feature branch.")
    return root_id


def _validate_family_tree(family: dict[str, tuple[str, Path, str, str, str]], root_id: str) -> dict[str, list[str]]:
    if root_id not in family:
        raise RuntimeError(f"Root task {root_id} is missing from the task queues.")
    if family[root_id][3] == "SUBTASK_DONE":
        raise RuntimeError("ROOT_TASK_CANNOT_BE_SUBTASK_DONE: only child records use this state.")
    children: dict[str, list[str]] = {}
    for task_id, (_queue, _path, _text, _state, parent) in family.items():
        if task_id == root_id:
            continue
        parent_root = root_task_id(parent)
        if parent_root != root_id or parent not in family:
            raise RuntimeError(f"INVALID_SUBTASK_PARENT: '{task_id}' must reference an existing parent in family {root_id}.")
        if parent == task_id:
            raise RuntimeError(f"INVALID_SUBTASK_PARENT: '{task_id}' cannot parent itself.")
        children.setdefault(parent, []).append(task_id)

    for parent_id in children:
        children[parent_id].sort(key=lambda value: int(CHILD_TASK_ID_RE.fullmatch(value).group(2)))

    for task_id in family:
        seen: set[str] = set()
        current = task_id
        while current != root_id:
            if current in seen:
                raise RuntimeError(f"SUBTASK_PARENT_CYCLE: cycle detected at '{current}'.")
            seen.add(current)
            parent = family[current][4]
            if parent not in family:
                raise RuntimeError(f"INVALID_SUBTASK_PARENT: missing parent '{parent}' for '{current}'.")
            current = parent
    terminal_states = {"SUBTASK_DONE", "PENDING_CHANGE", "DONE"}
    for parent_id, child_ids in children.items():
        if family[parent_id][3] in terminal_states:
            unfinished = [child for child in child_ids if family[child][3] not in terminal_states]
            if unfinished:
                raise RuntimeError(
                    f"SUBTASK_TERMINAL_PARENT_HAS_OPEN_CHILDREN: {parent_id} has open children {', '.join(unfinished)}."
                )
    return children


def _descendant_task_ids(children: dict[str, list[str]], parent_id: str) -> list[str]:
    result: list[str] = []
    pending = list(children.get(parent_id, []))
    while pending:
        task_id = pending.pop(0)
        result.append(task_id)
        pending[0:0] = children.get(task_id, [])
    return result


def _set_task_fields(
    text: str,
    *,
    state: str,
    review: str | None = None,
    branch: str | None = None,
    blocker: str | None = None,
) -> str:
    header, body = split_header_body(text)
    header = set_header_line(header, "state", state)
    if review is not None:
        header = set_header_line(header, "review", review)
    header = set_header_line(header, "branch", branch)
    header = set_header_line(header, "blocker", blocker)
    return header + body


def _is_family_task_path(path: str, root_id: str) -> bool:
    normalized = path.replace("\\", "/")
    parts = normalized.split("/")
    return (
        len(parts) == 3
        and parts[0] == "tasks"
        and parts[1] in {"todo", "active", "done"}
        and root_task_id(task_id_from_filename(parts[2]) or "") == root_id
    )


def _is_recoverable_unblocked_task(root: Path, path: str) -> bool:
    normalized = path.replace("\\", "/")
    parts = normalized.split("/")
    if len(parts) != 3 or parts[:2] != ["tasks", "todo"]:
        return False
    task_id = task_id_from_filename(parts[2])
    if not task_id or is_child_task_id(task_id):
        return False
    current_path = root / normalized
    current_header, _ = split_header_body(current_path.read_text(encoding="utf-8")) if current_path.is_file() else ("", "")
    current_state = parse_header_field(current_header, TASK_STATE_HEADER_RE)
    current_blocker = BLOCKER_RE.search(current_header)
    if current_state != "READY" or current_blocker:
        return False
    head = git(root, "show", f"HEAD:{normalized}", check=False)
    if head.returncode != 0:
        return False
    head_header, _ = split_header_body(head.stdout)
    deps = parse_depends_on(current_header)
    return parse_header_field(head_header, TASK_STATE_HEADER_RE) == "BLOCKED" and bool(deps) and all(
        is_dependency_satisfied(root, dep) for dep in deps
    )


def _assert_transition_recovery_changes(root: Path, root_id: str) -> None:
    """Allow retry only when an interrupted transition touched its family and dashboards."""
    permitted = {"tasks/ROOT.md", "ops/KANBAN.md", "ops/STATUS.md"}
    unexpected = [
        path for path in changed_paths(root)
        if path not in permitted
        and not _is_family_task_path(path, root_id)
        and not _is_recoverable_unblocked_task(root, path)
    ]
    if unexpected:
        raise RuntimeError(
            "Working tree contains changes outside the task-family transition; recover or commit them first: "
            + ", ".join(unexpected)
        )


def _task_queue_pathspecs(root: Path, filenames: list[str] | set[str]) -> set[str]:
    tracked = {
        line.strip().replace("\\", "/")
        for line in git(root, "ls-files", "--", "tasks/todo", "tasks/active", "tasks/done").stdout.splitlines()
        if line.strip()
    }
    result: set[str] = set()
    for filename in filenames:
        for queue in ("todo", "active", "done"):
            rel = f"tasks/{queue}/{filename}"
            if rel in tracked or (root / rel).exists():
                result.add(rel)
    return result


def _branch_child_records(root: Path, branch: str, root_id: str) -> dict[str, tuple[str, str]]:
    """Read committed child records from one task branch as id -> (filename, text)."""
    listing = git(root, "ls-tree", "-r", "--name-only", branch, "--", "tasks/todo", "tasks/active", "tasks/done", check=False)
    result: dict[str, tuple[str, str]] = {}
    if listing.returncode != 0:
        return result
    for rel in listing.stdout.splitlines():
        rel = rel.strip().replace("\\", "/")
        task_id = task_id_from_filename(Path(rel).name)
        if not task_id or not is_child_task_id(task_id) or root_task_id(task_id) != root_id:
            continue
        blob = git(root, "show", f"{branch}:{rel}", check=False)
        if blob.returncode == 0:
            result[task_id] = (Path(rel).name, blob.stdout)
    return result


def parse_header_field(header: str, pattern: re.Pattern[str]) -> str:
    m = pattern.search(header)
    return m.group(1).strip() if m else ""


def parse_depends_on(header: str) -> list[str]:
    raw = parse_header_field(header, DEPENDS_ON_RE)
    if not raw or raw.lower() in ("none", "[]", "n/a"):
        return []
    return TASK_ID_RE.findall(raw)


def is_dependency_satisfied(root: Path, dep_id: str) -> bool:
    found = find_task_file(root, dep_id)
    if not found:
        return False
    queue, path = found
    header, _ = split_header_body(path.read_text(encoding="utf-8"))
    st_m = re.search(r"^- state:\s*(\S+)", header, re.MULTILINE)
    rv_m = re.search(r"^- review:\s*(\S+)", header, re.MULTILINE)
    state = st_m.group(1) if st_m else ""
    review = rv_m.group(1) if rv_m else ""

    if queue == "done" and state in ("DONE", "PENDING_CHANGE") and review != "FIX_REQUIRED":
        return True
    if state == "PARENT":
        # A PARENT task is satisfied when all its listed child IDs are satisfied.
        ch_m = re.search(r"^- children:\s*(.*)$", header, re.MULTILINE)
        child_ids = TASK_ID_RE.findall(ch_m.group(1)) if ch_m else []
        return bool(child_ids) and all(is_dependency_satisfied(root, cid) for cid in child_ids)
    return False


def set_header_line(header: str, key: str, value: str | None) -> str:
    """Set `- <key>: <value>` in header, or remove it when value is None."""
    pat = re.compile(rf"^- {re.escape(key)}:\s*.*(?:\r?\n)?", re.MULTILINE)
    if value is None:
        return pat.sub("", header)
    line = f"- {key}: {value}\n"
    if pat.search(header):
        return pat.sub(lambda _m: line, header, count=1)
    # Insert right after `- state:` if present, else at end of header
    st = re.search(r"^- state:.*(?:\r?\n|$)", header, re.MULTILINE)
    if st:
        pos = st.end()
        prefix = header[:pos]
        if not prefix.endswith("\n"):
            prefix += "\n"
        return prefix + line + header[pos:]
    sep = "" if header.endswith("\n") else "\n"
    return header + sep + line


def append_allowed_test_edits(header: str, new_paths: list[str]) -> str:
    if not new_paths:
        return header
    existing: list[str] = []
    m = ALLOWED_TEST_EDITS_RE.search(header)
    if m:
        raw = re.sub(r"#.*$", "", m.group(1)).strip()
        if raw.startswith("[") and raw.endswith("]"):
            raw = raw[1:-1]
        for item in raw.split(","):
            cleaned = item.strip().strip("`'\" ").replace("\\", "/")
            if cleaned and cleaned.lower() not in ("none", "n/a"):
                existing.append(cleaned)
    for p in new_paths:
        norm = p.strip().replace("\\", "/").lstrip("./")
        if norm and norm not in existing:
            existing.append(norm)
    return set_header_line(header, "allowed_test_edits", "[" + ", ".join(existing) + "]")


def update_kanban_row(
    root: Path,
    task_id: str,
    *,
    new_state: str,
    new_review: str | None,
    new_rel_path: str,
) -> bool:
    kanban = root / "ops" / "KANBAN.md"
    if not kanban.exists():
        return False
    lines = kanban.read_text(encoding="utf-8").splitlines(keepends=True)
    changed = False
    out: list[str] = []
    prefix = f"| {task_id} |"
    for line in lines:
        if line.startswith(prefix):
            parts = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(parts) >= 6:
                parts[3] = new_state
                if new_review is not None:
                    parts[4] = new_review
                parts[5] = new_rel_path
                eol = "\r\n" if line.endswith("\r\n") else "\n"
                out.append("| " + " | ".join(parts) + " |" + eol)
                changed = True
                continue
        out.append(line)
    if changed:
        kanban.write_text("".join(out), encoding="utf-8")
    return changed


def update_root_md(
    root: Path,
    task_id: str,
    *,
    old_queue: str,
    new_queue: str,
    filename: str,
    state_label: str,
) -> bool:
    root_md = root / "tasks" / "ROOT.md"
    if not root_md.exists():
        return False
    text = root_md.read_text(encoding="utf-8")
    old_link = f"({old_queue}/{filename})"
    new_link = f"({new_queue}/{filename})"
    lines = text.splitlines(keepends=True)
    changed = False
    out: list[str] = []
    for line in lines:
        if f"[{task_id} " in line or old_link in line or new_link in line:
            updated = line.replace(old_link, new_link)
            # Replace the inline state token right after `): `
            updated = re.sub(
                r"(\):\s*)(?:\*\*)?`?(?:READY|IN_PROGRESS|BLOCKED|PENDING_CHANGE|DONE)`?(?:\*\*)?(?:\s*/\s*`?[A-Z_]+`?)?",
                rf"\1{state_label}",
                updated,
                count=1,
            )
            if updated != line:
                changed = True
            out.append(updated)
        else:
            out.append(line)
    if changed:
        root_md.write_text("".join(out), encoding="utf-8")
    return changed


def update_status_md(
    root: Path,
    *,
    old_rel: str | None = None,
    new_rel: str | None = None,
    status_line: str | None = None,
    current_task_line: str | None = None,
) -> bool:
    status_md = root / "ops" / "STATUS.md"
    if not status_md.exists():
        return False
    orig = status_md.read_text(encoding="utf-8")
    text = orig
    if old_rel and new_rel and old_rel != new_rel:
        text = text.replace(f"../{old_rel}", f"../{new_rel}")
        text = text.replace(old_rel, new_rel)
    text = UPDATED_AT_RE.sub(rf"\g<1>{now_iso()}", text, count=1)
    if status_line is not None:
        text = STATUS_STATE_RE.sub(lambda m: m.group(1) + status_line, text, count=1)
    if current_task_line is not None:
        text = CURRENT_TASK_RE.sub(lambda m: m.group(1) + current_task_line, text, count=1)
    if text != orig:
        status_md.write_text(text, encoding="utf-8")
        return True
    return False


def assert_no_global_edits_on_feature_branch(root: Path) -> None:
    dirty = changed_paths(root)
    forbidden = [
        p for p in dirty
        if p in GLOBAL_OPS_FILES or p.startswith("tasks/done/") or p.startswith("docs/milestone-review-")
    ]
    if forbidden:
        raise RuntimeError(
            "Feature branch must NOT modify global dashboards or historical docs: "
            + ", ".join(forbidden)
            + "\nRevert them first with: git checkout HEAD -- "
            + " ".join(forbidden)
        )


def collect_session_evidence_rows(ledger_dir: Path | None, root: Path | None = None) -> list[str]:
    """Return formatted, path-sanitized ledger receipt rows from the latest active session."""
    sid, entries = tl.load_latest_session(ledger_dir=ledger_dir, max_age_minutes=180)
    if not sid or not entries:
        return []
    base_root = root or DEFAULT_ROOT
    rows: list[str] = []
    for e in entries:
        cat = str(e.get("category") or "")
        status = str(e.get("status") or "").upper()
        if cat in ("shell", "mcp", "ide_check") and status in ("PASS", "OK", "FAIL"):
            tok = str(e.get("token") or "")
            tool = str(e.get("tool_name") or cat)
            raw_target = str(e.get("target") or "")
            if cat == "shell":
                clean_target = tl.sanitize_shell_command(raw_target, root=base_root)
            else:
                clean_target = tl._redact_local_paths(raw_target, root=base_root)
            target = clean_target.replace("|", "/").strip()[:100]
            rows.append(f"  - [{tok}] | {tool} | {target} | {status}")
    return rows[-20:]


def _read_git_blob_header(root: Path, ref: str, rel_path: str) -> tuple[str, str] | None:
    """Return (state, blocker) from a task file at a git ref, or None if unreadable."""
    proc = git(root, "show", f"{ref}:{rel_path}", check=False)
    if proc.returncode != 0:
        return None
    header, _ = split_header_body(proc.stdout)
    st_m = re.search(r"^- state:\s*(\S+)", header, re.MULTILINE)
    blk_m = re.search(r"^- blocker:\s*(.+)$", header, re.MULTILINE)
    st = st_m.group(1) if st_m else "?"
    blk = blk_m.group(1).strip() if blk_m else ""
    return st, blk


def cmd_status(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    base = hc.resolve_default_base_branch(root, args.base_branch)
    branch = current_branch(root) or "(detached)"
    dirty = status_porcelain(root)
    print(f"Branch: {branch} ({'CLEAN' if not dirty else f'{len(dirty)} uncommitted change(s)'})")

    ledger_dir = root / ".supervisor" / "ledger"
    for label, queue in (("ACTIVE", "active"), ("READY", "todo"), ("BLOCKED", "todo"), ("ESCALATED", "active")):
        qdir = root / "tasks" / queue
        items: list[str] = []
        if qdir.exists():
            for md in sorted(qdir.glob("*.md")):
                task_id = task_id_from_filename(md.name)
                if not task_id or is_child_task_id(task_id):
                    continue
                header, _ = split_header_body(md.read_text(encoding="utf-8"))
                st_m = re.search(r"^- state:\s*(\S+)", header, re.MULTILINE)
                st = st_m.group(1) if st_m else "?"
                if label == "ACTIVE":
                    tid = task_id
                    if trt.is_task_auto_blocked(tid, ledger_dir=ledger_dir):
                        continue
                    br_m = re.search(r"^- branch:\s*(\S+)", header, re.MULTILINE)
                    task_branch = br_m.group(1) if br_m else f"task/{tid}"
                    rel_active = f"tasks/active/{md.name}"

                    master_st = st
                    if branch != base:
                        m_info = _read_git_blob_header(root, base, rel_active)
                        if m_info:
                            master_st = m_info[0]

                    br_st: str | None = None
                    br_blk = ""
                    branch_exists = bool(
                        task_branch
                        and git(root, "rev-parse", "--verify", "--quiet", task_branch, check=False).returncode == 0
                    )
                    if branch_exists:
                        if branch == task_branch:
                            blk_m = re.search(r"^- blocker:\s*(.+)$", header, re.MULTILINE)
                            br_st = st
                            br_blk = blk_m.group(1).strip() if blk_m else ""
                        else:
                            b_info = _read_git_blob_header(root, task_branch, rel_active)
                            if b_info:
                                br_st, br_blk = b_info

                    br_tag = f" [{task_branch}]" if task_branch else ""
                    if br_st is not None and br_st != master_st:
                        state_part = f"master: {master_st} | branch: {br_st}"
                    elif br_st is None and task_branch:
                        state_part = f"{master_st} | branch missing"
                    else:
                        state_part = master_st
                    blk_part = f" — {br_blk[:72]}" if br_st == "BLOCKED" and br_blk else ""
                    items.append(f"  - {md.name} ({state_part}){br_tag}{blk_part}")
                elif label == "ESCALATED":
                    run_state = trt.get_task_run_state(task_id, ledger_dir=ledger_dir)
                    if run_state.get("auto_blocked_at"):
                        role = run_state.get("escalation_role", "reviewer")
                        reason = run_state.get("escalation_reason", "REPEATED_UNFINISHED_RUNS")
                        items.append(f"  - {md.name} ({reason} → {role}; reviewer action required)")
                elif st == label:
                    br_m = re.search(r"^- branch:\s*(\S+)", header, re.MULTILINE)
                    br = f" [{br_m.group(1)}]" if br_m else ""
                    items.append(f"  - {md.name} ({st}){br}")
        print(f"{label} ({len(items)}):")
        for item in items:
            print(item)
    return 0


def _validate_worker_text(value: str, label: str, *, max_length: int, one_line: bool = True) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise RuntimeError(f"{label} is required.")
    if len(cleaned) > max_length or not SAFE_TASK_TEXT_RE.fullmatch(cleaned):
        raise RuntimeError(f"{label} must be plain text of at most {max_length} characters.")
    if one_line and ("\n" in cleaned or "\r" in cleaned):
        raise RuntimeError(f"{label} must be a single line.")
    return cleaned


def _validate_batch_text(value: Any, label: str, *, max_length: int, one_line: bool = True) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"INVALID_SUBTASK_BATCH: {label} must be a string.")
    return _validate_worker_text(value, label, max_length=max_length, one_line=one_line)


def _validate_batch_artifact(value: Any, label: str, *, allow_file_only: bool = False) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"INVALID_SUBTASK_BATCH: {label} must be a string.")
    return _normalize_subtask_artifact(value, allow_file_only=allow_file_only)


def _normalize_subtask_artifact(value: str, *, allow_file_only: bool = False) -> str:
    artifact = _validate_worker_text(value, "--artifact", max_length=240)
    if "#" not in artifact:
        if not allow_file_only:
            raise RuntimeError("Each --artifact must identify a concrete file and symbol/block as path#symbol.")
        normalized = artifact.replace("\\", "/").strip()
        if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
            raise RuntimeError(f"Invalid --artifact reference '{artifact}'. Use a repository-relative file path or path#symbol.")
        if any(part in ("", ".", "..") for part in normalized.split("/")):
            raise RuntimeError(f"Invalid --artifact path '{artifact}'.")
        stem = Path(normalized).stem or "file"
        return f"{normalized}#{stem}"
    path_part, symbol = artifact.split("#", 1)
    normalized = path_part.replace("\\", "/")
    if not symbol.strip() or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise RuntimeError(f"Invalid --artifact reference '{artifact}'. Use a repository-relative path#symbol.")
    if any(part in ("", ".", "..") for part in normalized.split("/")):
        raise RuntimeError(
            f"Invalid --artifact path '{path_part}' (must be a repo-relative file path like 'src/path/File.ext', not a directory ending with '/')."
        )
    return f"{normalized}#{symbol.strip()}"


def _subtask_creation_key(args: argparse.Namespace, parent_id: str, artifacts: list[str], scopes: list[str], criteria: list[str]) -> str:
    payload = {
        "parent": parent_id,
        "type": args.task_type,
        "title": args.title.strip(),
        "objective": args.objective.strip(),
        "artifacts": artifacts,
        "scope": scopes,
        "acceptance": criteria,
        "estimated_total_lines": args.estimated_total_lines,
        "subtask_kind": args.subtask_kind,
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:SUBTASK_HASH_LENGTH]


def _render_subtask_file(
    *, task_id: str, parent_id: str, role: str, task_type: str, title: str, objective: str,
    artifacts: list[str], scopes: list[str], criteria: list[str], estimated_total_lines: int,
    creation_key: str, subtask_kind: str, batch_key: str = "", batch_size: int = 0, planned_by: str = "",
    plan_trigger: str = "", body_override: str = "",
) -> str:
    lines = [
        f"# {task_id} — {title}",
        "",
        f"- created_at: {now_iso()}",
        f"- type: {task_type}",
        f"- role: {role}",
        "- state: READY",
        "- review: NOT_REQUESTED",
        f"- parent: {parent_id}",
        "- depends_on: none",
        f"- estimated_total_lines: {estimated_total_lines}",
        f"- subtask_kind: {subtask_kind}",
        f"- creation_hash: {creation_key}",
    ]
    if plan_trigger:
        lines.append(f"- plan_trigger: {plan_trigger}")
    if batch_key:
        lines.extend([f"- batch_hash: {batch_key}", f"- batch_size: {batch_size}", f"- planned_by: {planned_by}"])
    lines.extend([""])
    if body_override:
        lines.extend([body_override.rstrip(), ""])
        return "\n".join(lines)
    lines.extend(["## Objective", "", objective, "", "## Scope", ""])
    lines.extend(f"{index}. `{artifact}` — {scope}" for index, (artifact, scope) in enumerate(zip(artifacts, scopes), 1))
    lines.extend(["", "## Acceptance Criteria", ""])
    lines.extend(f"- {criterion}" for criterion in criteria)
    lines.append("")
    return "\n".join(lines)


def _task_creation_key(text: str) -> str:
    header, _body = split_header_body(text)
    return parse_header_field(header, SUBTASK_CREATION_KEY_RE)


def _subtask_batch_key(text: str) -> str:
    header, _body = split_header_body(text)
    return parse_header_field(header, SUBTASK_BATCH_KEY_RE)


def _subtask_batch_size(text: str) -> int:
    header, _body = split_header_body(text)
    raw = parse_header_field(header, SUBTASK_BATCH_SIZE_RE)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _subtask_planned_by(text: str) -> str:
    header, _body = split_header_body(text)
    return parse_header_field(header, SUBTASK_PLANNED_BY_RE)


def _subtask_kind(text: str) -> str:
    header, _body = split_header_body(text)
    return parse_header_field(header, SUBTASK_KIND_HEADER_RE)


def _subtask_plan_trigger(text: str) -> str:
    header, _body = split_header_body(text)
    return parse_header_field(header, SUBTASK_PLAN_TRIGGER_RE)


def _next_subtask_sequence(family: dict[str, tuple[str, Path, str, str, str]]) -> int:
    sequences = [
        int(match.group(2)) for task_id in family
        if (match := CHILD_TASK_ID_RE.fullmatch(task_id)) is not None
    ]
    return max(sequences, default=0) + 1


def _mark_max_subtask_stop(root: Path, root_id: str, family: dict[str, tuple[str, Path, str, str, str]]) -> None:
    task_rel = f"tasks/active/{family[root_id][1].name}"
    record = trt.collect_blocked_task_metrics(
        root=root,
        task_id=root_id,
        task_rel=task_rel,
        task_text=family[root_id][2],
        blocker="MAX_SUBTASK_COUNT_ERROR: the root task family reached its hard limit of 20 tasks.",
        trigger="max_subtask_count",
        ledger_dir=root / ".supervisor" / "ledger",
        auto_block_committed=False,
    )
    record["event_key"] = f"{root_id}:MAX_SUBTASK_COUNT_ERROR:{len(family)}"
    trt.append_blocked_task_metrics(record, ledger_dir=root / ".supervisor" / "ledger")
    trt.mark_task_auto_blocked(root_id, ledger_dir=root / ".supervisor" / "ledger", reason="MAX_SUBTASK_COUNT_ERROR")


def _mark_subtask_plan_capacity_stop(
    root: Path, root_id: str, family: dict[str, tuple[str, Path, str, str, str]],
) -> None:
    task_rel = f"tasks/active/{family[root_id][1].name}"
    record = trt.collect_blocked_task_metrics(
        root=root,
        task_id=root_id,
        task_rel=task_rel,
        task_text=family[root_id][2],
        blocker="SUBTASK_PLAN_CAPACITY_ERROR: fewer than three family records remain for the planner and two work subtasks.",
        trigger="subtask_plan_capacity",
        ledger_dir=root / ".supervisor" / "ledger",
        auto_block_committed=False,
    )
    record["event_key"] = f"{root_id}:SUBTASK_PLAN_CAPACITY_ERROR:{len(family)}"
    trt.append_blocked_task_metrics(record, ledger_dir=root / ".supervisor" / "ledger")
    trt.mark_task_auto_blocked(
        root_id, ledger_dir=root / ".supervisor" / "ledger", reason="SUBTASK_PLAN_CAPACITY_ERROR",
    )


def _ensure_unfinished_plan_child(root: Path, root_id: str) -> str:
    """Reconcile the first supported unfinished run into one durable planning child."""
    ledger_dir = root / ".supervisor" / "ledger"
    run_state = trt.get_task_run_state(root_id, ledger_dir=ledger_dir)
    runs = run_state.get("runs") if isinstance(run_state.get("runs"), list) else []
    count = int(run_state.get("consecutive_unfinished") or len(runs))
    if run_state.get("auto_blocked_at") or count != 1 or len(runs) != 1:
        return "NO_UNFINISHED_PLAN_REQUIRED"
    run = runs[0]
    if not isinstance(run, dict) or run.get("reason") not in ("circuit_breaker", "compaction_halt"):
        return "NO_UNFINISHED_PLAN_REQUIRED"
    run_key = str(run.get("run_key") or "").strip()
    if not run_key:
        return "NO_UNFINISHED_PLAN_REQUIRED"

    family = task_family_files(root, root_id)
    _validate_family_tree(family, root_id)
    root_record = family.get(root_id)
    if not root_record or root_record[0] != "active" or root_record[3] != "IN_PROGRESS":
        raise RuntimeError("SUBTASK_PLAN_ROOT_NOT_IN_PROGRESS: active root task must remain IN_PROGRESS.")

    plan_key = hashlib.sha256(
        json.dumps(
            {"root": root_id, "unfinished_run": run_key, "kind": "recovery_planner"},
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:SUBTASK_HASH_LENGTH]
    for existing_id, (_queue, _path, text, _state, parent_id) in family.items():
        if parent_id == root_id and _task_creation_key(text) == plan_key:
            return f"PLANNING_CHILD_EXISTS:{existing_id}"

    open_children = [
        task_id for task_id, record in family.items()
        if task_id != root_id and record[3] not in ("SUBTASK_DONE", "PENDING_CHANGE", "DONE")
    ]
    if open_children:
        return f"OPEN_SUBTASK_EXISTS:{min(open_children)}"

    # Reserve one planning record plus the minimum two useful work records.
    if len(family) > SUBTASK_MAX_FAMILY_SIZE - 3:
        _mark_subtask_plan_capacity_stop(root, root_id, family)
        raise RuntimeError(
            "SUBTASK_PLAN_CAPACITY_ERROR: fewer than three family slots remain for one planner and two work subtasks; "
            "the root is locked for reviewer. Stop this agent run."
        )

    sequence = _next_subtask_sequence(family)
    if sequence > 99:
        _mark_subtask_plan_capacity_stop(root, root_id, family)
        raise RuntimeError("SUBTASK_PLAN_CAPACITY_ERROR: child sequence space cannot reserve a planner and two work tasks.")

    root_header, _root_body = split_header_body(root_record[2])
    task_type = parse_header_field(root_header, TASK_TYPE_HEADER_RE) or "improvement"
    role = parse_header_field(root_header, TASK_ROLE_HEADER_RE) or "developer"
    estimate_match = TASK_ESTIMATED_TOTAL_LINES_RE.search(root_header)
    estimate = min(500, max(1, int(estimate_match.group(1)) - 1)) if estimate_match else 100
    title = "Plan remaining work into concrete subtasks"
    child_id = f"{root_id}-{sequence:02d}"
    objective = (
        "Break the remaining parent scope into 2-10 smaller non-overlapping work subtasks: "
        "write a flat JSON array to `.qwen/subtask-plan.json` with items "
        "`[{\"title\":\"...\",\"artifact\":\"src/path/File.ext\",\"acceptance\":\"...\",\"estimated_lines\":60}]` "
        "(`artifact` must be a repo-relative file path, not a directory ending with `/`), "
        f"then create the batch and close this planner with `npm run task:subtask-done -- {child_id}` (no `--summary`). "
        "OK: `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json`; "
        "WRONG: `cd ... && npm run task:subtask-create-batch ...` or `npm run task:subtask-create-batch -- task/<id> --plan ...`. "
        "Do not edit implementation files during planning. "
        "If no useful two-way split exists, do not invent filler work; finish this planner with "
        f"`npm run task:subtask-done -- {child_id} --summary \"NO_SPLIT_REQUIRED: <reason>\"`."
    )
    artifact = _normalize_subtask_artifact(f"tasks/active/{root_record[1].name}#Scope")
    filename = f"{child_id}-{task_type}-{root_id}-plan-remaining-work.md"
    child_path = root / "tasks" / "todo" / filename
    if child_path.exists():
        raise RuntimeError(f"SUBTASK_ID_COLLISION: refusing to overwrite '{child_path.name}'.")
    text = _render_subtask_file(
        task_id=child_id,
        parent_id=root_id,
        role=role,
        task_type=task_type,
        title=title,
        objective=objective,
        artifacts=[artifact],
        scopes=["Write `.qwen/subtask-plan.json` (2-10 flat subtask objects) and create the batch via `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json`."],
        criteria=[
            "Every remaining parent step is mapped to a non-overlapping work subtask in `.qwen/subtask-plan.json`, or an auditable no-split reason is recorded.",
            "A useful split is created as one validated `task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json` call before implementation resumes.",
        ],
        estimated_total_lines=estimate,
        creation_key=plan_key,
        subtask_kind="planning",
    )
    atomic_write_text(child_path, text)
    return f"PLANNING_CHILD_CREATED:{child_id}"


def _ensure_verify_failure_plan_child(
    root: Path, root_id: str, *, trigger_key: str, reason: str = "",
) -> str:
    """Create one durable READY planning child after repeated in-session verification failures."""
    family = task_family_files(root, root_id)
    _validate_family_tree(family, root_id)
    root_record = family.get(root_id)
    if not root_record or root_record[0] != "active" or root_record[3] != "IN_PROGRESS":
        raise RuntimeError("SUBTASK_PLAN_ROOT_NOT_IN_PROGRESS: active root task must remain IN_PROGRESS.")

    clean_key = (trigger_key or "verify_failures").strip()[:120]
    plan_key = hashlib.sha256(
        json.dumps(
            {"root": root_id, "trigger": "verify_failures", "trigger_key": clean_key, "kind": "verify_recovery_planner"},
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:SUBTASK_HASH_LENGTH]
    for existing_id, (_queue, _path, text, _state, parent_id) in family.items():
        if parent_id == root_id and _task_creation_key(text) == plan_key:
            return f"PLANNING_CHILD_EXISTS:{existing_id}"

    open_children = [
        task_id for task_id, record in family.items()
        if task_id != root_id and record[3] not in ("SUBTASK_DONE", "PENDING_CHANGE", "DONE")
    ]
    if open_children:
        return f"OPEN_SUBTASK_EXISTS:{min(open_children)}"

    if len(family) > SUBTASK_MAX_FAMILY_SIZE - 3:
        _mark_subtask_plan_capacity_stop(root, root_id, family)
        raise RuntimeError(
            "SUBTASK_PLAN_CAPACITY_ERROR: fewer than three family slots remain for one planner and two work subtasks; "
            "the root is locked for reviewer. Stop this agent run."
        )

    sequence = _next_subtask_sequence(family)
    if sequence > 99:
        _mark_subtask_plan_capacity_stop(root, root_id, family)
        raise RuntimeError("SUBTASK_PLAN_CAPACITY_ERROR: child sequence space cannot reserve a planner and two work tasks.")

    root_header, _root_body = split_header_body(root_record[2])
    task_type = parse_header_field(root_header, TASK_TYPE_HEADER_RE) or "improvement"
    role = parse_header_field(root_header, TASK_ROLE_HEADER_RE) or "developer"
    estimate_match = TASK_ESTIMATED_TOTAL_LINES_RE.search(root_header)
    estimate = min(500, max(1, int(estimate_match.group(1)) - 1)) if estimate_match else 100

    clean_reason = re.sub(r"[\x00-\x1f]+", " ", (reason or "").strip())[:240]
    reason_suffix = f" Trigger: {clean_reason}." if clean_reason else ""
    title = "Plan recovery split after repeated verification failures"
    child_id = f"{root_id}-{sequence:02d}"
    objective = (
        "Automatic planning triggered after repeated verification/test failures in this session."
        f"{reason_suffix} "
        "Inspect spilled logs one subcommand per call (OK: `npm run out -- errors latest`; WRONG: piping/chaining multiple subcommands with `|`, `&&`, `;` or reading `.tool-out/` directly), "
        "write a flat JSON array (2-10 subtasks) to `.qwen/subtask-plan.json` with items "
        "`[{\"title\":\"...\",\"artifact\":\"src/path/File.ext\",\"acceptance\":\"...\",\"estimated_lines\":60}]` "
        "(`artifact` must be a repo-relative file path, not a directory ending with `/`), "
        "then run `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json` "
        f"(WRONG: `cd ... && ...` or passing a task ID / `--plan`), followed by `npm run task:subtask-done -- {child_id}` (no `--summary`). "
        "Do not edit implementation files during planning. `NO_SPLIT_REQUIRED` is disabled for failure-triggered planners."
    )
    artifact = _normalize_subtask_artifact(f"tasks/active/{root_record[1].name}#Scope")
    filename = f"{child_id}-{task_type}-{root_id}-plan-verify-recovery.md"
    child_path = root / "tasks" / "todo" / filename
    if child_path.exists():
        raise RuntimeError(f"SUBTASK_ID_COLLISION: refusing to overwrite '{child_path.name}'.")
    text = _render_subtask_file(
        task_id=child_id,
        parent_id=root_id,
        role=role,
        task_type=task_type,
        title=title,
        objective=objective,
        artifacts=[artifact],
        scopes=[
            "Inspect failing gate logs via `npm run out`, write `.qwen/subtask-plan.json` (2-10 isolated subtasks), and run `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json`.",
        ],
        criteria=[
            "A validated 2-10 subtask batch is created via `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json` covering all remaining fixes/scope.",
            "Each work subtask isolates one root cause or artifact (file path or `path#symbol`) with a concrete verification criterion.",
        ],
        estimated_total_lines=estimate,
        creation_key=plan_key,
        subtask_kind="planning",
        plan_trigger="verify_failures",
    )
    atomic_write_text(child_path, text)
    return f"PLANNING_CHILD_CREATED:{child_id}"


def cmd_subtask_plan(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    root_id = _require_subtask_branch(root)
    trigger = getattr(args, "trigger", "unfinished_run") or "unfinished_run"
    if trigger == "verify_failures":
        result = _ensure_verify_failure_plan_child(
            root,
            root_id,
            trigger_key=getattr(args, "trigger_key", "") or "verify_failures",
            reason=getattr(args, "reason", "") or "",
        )
    else:
        result = _ensure_unfinished_plan_child(root, root_id)
    print(f"[{result}] Root task {root_id}.")
    return 0


def cmd_subtask_create(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    root_id = _require_subtask_branch(root)
    parent_id = args.parent_id.strip()
    if root_task_id(parent_id) != root_id or not (ROOT_TASK_ID_RE.fullmatch(parent_id) or CHILD_TASK_ID_RE.fullmatch(parent_id)):
        raise RuntimeError("INVALID_SUBTASK_PARENT: parent must be the current root task or one of its child tasks.")

    title = _validate_worker_text(args.title, "--title", max_length=120)
    objective = _validate_worker_text(args.objective, "--objective", max_length=500)
    artifacts = [_normalize_subtask_artifact(value) for value in args.artifact]
    scopes = [_validate_worker_text(value, "--scope", max_length=300) for value in args.scope]
    criteria = [_validate_worker_text(value, "--acceptance", max_length=300) for value in args.acceptance]
    if not artifacts or len(artifacts) != len(scopes):
        raise RuntimeError("Provide the same non-zero number of --artifact and --scope values.")
    if not criteria:
        raise RuntimeError("Provide at least one concrete --acceptance criterion.")
    if args.estimated_total_lines < 1 or args.estimated_total_lines > 500:
        raise RuntimeError("--estimated-total-lines must be between 1 and 500.")

    family = task_family_files(root, root_id)
    children = _validate_family_tree(family, root_id)
    parent = family.get(parent_id)
    if not parent or parent[0] != "active" or parent[3] != "IN_PROGRESS":
        raise RuntimeError("SUBTASK_PARENT_NOT_IN_PROGRESS: parent must be IN_PROGRESS in tasks/active/.")
    key = _subtask_creation_key(args, parent_id, artifacts, scopes, criteria)
    for existing_id, (_queue, _path, text, _state, _parent) in family.items():
        if _task_creation_key(text) == key:
            print(f"[OK] Existing child task {existing_id} matches this request; no duplicate was created.")
            return 0

    if len(family) >= SUBTASK_MAX_FAMILY_SIZE:
        _mark_max_subtask_stop(root, root_id, family)
        raise RuntimeError(
            f"MAX_SUBTASK_COUNT_ERROR: family {root_id} already has {len(family)} tasks; "
            f"the hard limit is {SUBTASK_MAX_FAMILY_SIZE} including the root. Task was not created; "
            "the root is locked for reviewer. Stop this agent run."
        )

    existing_sequences = [
        int(match.group(2)) for task_id in family
        if (match := CHILD_TASK_ID_RE.fullmatch(task_id)) is not None
    ]
    next_sequence = max(existing_sequences, default=0) + 1
    if next_sequence > 99:
        _mark_max_subtask_stop(root, root_id, family)
        raise RuntimeError("MAX_SUBTASK_COUNT_ERROR: child sequence space is exhausted.")

    child_id = f"{root_id}-{next_sequence:02d}"
    parent_role = parse_header_field(split_header_body(parent[2])[0], TASK_ROLE_HEADER_RE) or "developer"
    filename_title = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48].strip("-") or "subtask"
    filename = f"{child_id}-{args.task_type}-{parent_id}-{filename_title}.md"
    child_path = root / "tasks" / "todo" / filename
    if child_path.exists():
        raise RuntimeError(f"SUBTASK_ID_COLLISION: refusing to overwrite '{child_path.name}'.")

    text = _render_subtask_file(
        task_id=child_id,
        parent_id=parent_id,
        role=parent_role,
        task_type=args.task_type,
        title=title,
        objective=objective,
        artifacts=artifacts,
        scopes=scopes,
        criteria=criteria,
        estimated_total_lines=args.estimated_total_lines,
        creation_key=key,
        subtask_kind=args.subtask_kind,
    )
    atomic_write_text(child_path, text)
    advice = " Recommended: keep initial decomposition to 10 or fewer child tasks." if len(family) >= 10 else ""
    print(f"[OK] Created READY child task {child_id} under {parent_id} on branch task/{root_id}.{advice}")
    return 0


FLAT_SUBTASK_ALLOWED_KEYS = frozenset({
    "title",
    "artifact",
    "artifacts",
    "acceptance",
    "description",
    "estimated_lines",
    "estimated_total_lines",
})
FLAT_BATCH_EXAMPLE = (
    '[{"title":"Fix parser","artifact":"src/path/File.ext#symbol",'
    '"acceptance":"Unit test passes","estimated_lines":60}, ...]'
)


def _normalize_flat_subtask_batch(
    items: list[Any], *, parent_estimate: int | None,
) -> dict[str, Any]:
    if not 2 <= len(items) <= 10:
        raise RuntimeError(
            "INVALID_SUBTASK_BATCH: flat JSON plan must be an array of 2 to 10 subtask objects. "
            f"Example: {FLAT_BATCH_EXAMPLE}"
        )
    default_estimate = min(80, max(1, parent_estimate - 1)) if parent_estimate is not None else 80
    steps: list[dict[str, Any]] = []
    subtasks: list[dict[str, Any]] = []
    for index, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise RuntimeError(
                f"INVALID_SUBTASK_BATCH: item {index} must be a JSON object. Example: {FLAT_BATCH_EXAMPLE}"
            )
        unknown = sorted(set(raw) - FLAT_SUBTASK_ALLOWED_KEYS)
        if unknown:
            raise RuntimeError(
                f"INVALID_SUBTASK_BATCH: item {index} has unknown field(s): {', '.join(unknown)}. "
                f"Allowed fields: title, artifact (or artifacts), acceptance, description (optional), estimated_lines (optional)."
            )
        title = _validate_batch_text(raw.get("title"), f"subtask {index} title", max_length=120)
        has_artifact = "artifact" in raw
        has_artifacts = "artifacts" in raw
        if has_artifact == has_artifacts:
            raise RuntimeError(
                f"INVALID_SUBTASK_BATCH: subtask {index} ('{title}') must specify 'artifact' (file path or \"path#symbol\") or 'artifacts' (list)."
            )
        if has_artifact:
            artifact_list = [_validate_batch_artifact(raw.get("artifact"), f"subtask {index} artifact", allow_file_only=True)]
        else:
            raw_artifacts = raw.get("artifacts")
            if not isinstance(raw_artifacts, list) or not raw_artifacts:
                raise RuntimeError(
                    f"INVALID_SUBTASK_BATCH: subtask {index} ('{title}') 'artifacts' must be a non-empty list of file paths or 'path#symbol' strings."
                )
            artifact_list = [
                _validate_batch_artifact(val, f"subtask {index} artifact {art_idx}", allow_file_only=True)
                for art_idx, val in enumerate(raw_artifacts, 1)
            ]

        raw_desc = raw.get("description")
        if raw_desc is None or (isinstance(raw_desc, str) and not raw_desc.strip()):
            description = title
        else:
            description = _validate_batch_text(raw_desc, f"subtask {index} description", max_length=800)

        raw_acceptance = raw.get("acceptance")
        if isinstance(raw_acceptance, str):
            acceptance = [_validate_batch_text(raw_acceptance, f"subtask {index} acceptance", max_length=300)]
        elif isinstance(raw_acceptance, list) and raw_acceptance:
            acceptance = [
                _validate_batch_text(val, f"subtask {index} acceptance", max_length=300)
                for val in raw_acceptance
            ]
        else:
            raise RuntimeError(
                f"INVALID_SUBTASK_BATCH: subtask {index} ('{title}') needs 'acceptance' as a string or non-empty list of strings."
            )

        if "estimated_lines" in raw and "estimated_total_lines" in raw:
            raise RuntimeError(
                f"INVALID_SUBTASK_BATCH: subtask {index} ('{title}') must specify only one of 'estimated_lines' or 'estimated_total_lines'."
            )
        if "estimated_lines" in raw:
            estimate = raw.get("estimated_lines")
        elif "estimated_total_lines" in raw:
            estimate = raw.get("estimated_total_lines")
        else:
            estimate = default_estimate

        step_ids: list[str] = []
        for art_idx, artifact in enumerate(artifact_list, 1):
            step_id = f"S{index}" if len(artifact_list) == 1 else f"S{index}_{art_idx}"
            step_ids.append(step_id)
            steps.append({"id": step_id, "title": title, "artifact": artifact})

        subtasks.append({
            "title": title,
            "description": description,
            "step_ids": step_ids,
            "acceptance": acceptance,
            "estimated_total_lines": estimate,
        })
    return {"steps": steps, "subtasks": subtasks}


def _decode_subtask_batch(
    *,
    plan_file: str = "",
    plan_json: str = "",
    plan_base64: str = "",
    root: Path | None = None,
    parent_estimate: int | None = None,
) -> dict[str, Any]:
    try:
        if plan_file:
            base = (root or Path.cwd()).resolve()
            candidate = Path(plan_file)
            resolved = candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()
            try:
                resolved.relative_to(base)
            except ValueError as exc:
                raise RuntimeError("INVALID_SUBTASK_BATCH: --plan-file must be inside the repository root.") from exc
            if not resolved.is_file():
                raise RuntimeError(f"INVALID_SUBTASK_BATCH: plan file not found: '{plan_file}'.")
            raw_bytes = resolved.read_bytes()
            if len(raw_bytes) > 24576:
                raise RuntimeError("INVALID_SUBTASK_BATCH: JSON plan file must not exceed 24 KiB.")
            data = json.loads(raw_bytes.decode("utf-8"))
        elif plan_json:
            if len(plan_json.encode("utf-8")) > 24576:
                raise RuntimeError("INVALID_SUBTASK_BATCH: JSON plan must not exceed 24 KiB.")
            data = json.loads(plan_json)
        else:
            encoded = plan_base64
            if not encoded or len(encoded) > 32768 or not re.fullmatch(r"[A-Za-z0-9_=-]+", encoded):
                raise RuntimeError("INVALID_SUBTASK_BATCH: provide a URL-safe base64 JSON plan no larger than 24 KiB.")
            padded = encoded + "=" * ((4 - len(encoded) % 4) % 4)
            raw = base64.b64decode(padded, altchars=b"-_", validate=True)
            data = json.loads(raw.decode("utf-8"))
    except RuntimeError:
        raise
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"INVALID_SUBTASK_BATCH: plan must be valid JSON. Example flat array: {FLAT_BATCH_EXAMPLE}"
        ) from exc
    if isinstance(data, list):
        return _normalize_flat_subtask_batch(data, parent_estimate=parent_estimate)
    if isinstance(data, dict) and set(data) == {"subtasks"} and isinstance(data.get("subtasks"), list):
        return _normalize_flat_subtask_batch(data["subtasks"], parent_estimate=parent_estimate)
    if not isinstance(data, dict) or set(data) != {"steps", "subtasks"}:
        raise RuntimeError(
            "INVALID_SUBTASK_BATCH: provide a flat JSON array of 2-10 subtask objects "
            f"(e.g. {FLAT_BATCH_EXAMPLE}) or legacy {{\"steps\":[...],\"subtasks\":[...]}}."
        )
    return data


def _validate_subtask_batch_plan(
    data: dict[str, Any], *, parent_estimate: int | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_steps = data.get("steps")
    raw_subtasks = data.get("subtasks")
    if not isinstance(raw_steps, list) or len(raw_steps) < 2:
        raise RuntimeError("INVALID_SUBTASK_BATCH: steps must contain at least two numbered work steps.")
    if not isinstance(raw_subtasks, list) or not 2 <= len(raw_subtasks) <= 10:
        raise RuntimeError("INVALID_SUBTASK_BATCH: subtasks must contain between 2 and 10 work tasks.")

    steps: list[dict[str, Any]] = []
    step_ids: set[str] = set()
    for index, raw in enumerate(raw_steps, 1):
        if not isinstance(raw, dict) or set(raw) != {"id", "title", "artifact"}:
            raise RuntimeError(f"INVALID_SUBTASK_BATCH: step {index} must have exactly id, title, and artifact.")
        step_id = _validate_batch_text(raw.get("id"), f"step {index} id", max_length=16)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,15}", step_id) or step_id in step_ids:
            raise RuntimeError(f"INVALID_SUBTASK_BATCH: step ID '{step_id}' is invalid or duplicated.")
        step_ids.add(step_id)
        steps.append({
            "id": step_id,
            "title": _validate_batch_text(raw.get("title"), f"step {step_id} title", max_length=120),
            "artifact": _validate_batch_artifact(raw.get("artifact"), f"step {step_id} artifact"),
        })

    subtasks: list[dict[str, Any]] = []
    titles: set[str] = set()
    coverage: dict[str, int] = {step_id: 0 for step_id in step_ids}
    for index, raw in enumerate(raw_subtasks, 1):
        if not isinstance(raw, dict) or set(raw) != {"title", "description", "step_ids", "acceptance", "estimated_total_lines"}:
            raise RuntimeError(
                f"INVALID_SUBTASK_BATCH: subtask {index} must have exactly title, description, step_ids, acceptance, and estimated_total_lines."
            )
        title = _validate_batch_text(raw.get("title"), f"subtask {index} title", max_length=120)
        if title.casefold() in titles:
            raise RuntimeError(f"INVALID_SUBTASK_BATCH: duplicate subtask title '{title}'.")
        titles.add(title.casefold())
        description = _validate_batch_text(raw.get("description"), f"subtask {index} description", max_length=800)
        raw_ids = raw.get("step_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise RuntimeError(f"INVALID_SUBTASK_BATCH: '{title}' must map at least one plan step.")
        mapped_ids: list[str] = []
        for raw_id in raw_ids:
            step_id = _validate_batch_text(raw_id, f"{title} step ID", max_length=16)
            if step_id not in coverage or step_id in mapped_ids:
                raise RuntimeError(f"INVALID_SUBTASK_BATCH: '{title}' maps an unknown or repeated step '{step_id}'.")
            mapped_ids.append(step_id)
            coverage[step_id] += 1
        if len(mapped_ids) == len(steps):
            raise RuntimeError(f"INVALID_SUBTASK_BATCH: '{title}' covers the entire plan and is not a smaller subtask.")
        raw_acceptance = raw.get("acceptance")
        if not isinstance(raw_acceptance, list) or not raw_acceptance:
            raise RuntimeError(f"INVALID_SUBTASK_BATCH: '{title}' needs at least one acceptance criterion.")
        acceptance = [
            _validate_batch_text(value, f"{title} acceptance criterion", max_length=300)
            for value in raw_acceptance
        ]
        estimate = raw.get("estimated_total_lines")
        if isinstance(estimate, bool) or not isinstance(estimate, int) or not 1 <= estimate <= 500:
            raise RuntimeError(f"INVALID_SUBTASK_BATCH: '{title}' estimated_total_lines must be an integer from 1 to 500.")
        if parent_estimate is not None and estimate >= parent_estimate:
            raise RuntimeError(
                f"INVALID_SUBTASK_BATCH: '{title}' estimate ({estimate}) must be below its parent estimate ({parent_estimate})."
            )
        mapped_steps = [next(step for step in steps if step["id"] == step_id) for step_id in mapped_ids]
        subtasks.append({
            "title": title,
            "description": description,
            "step_ids": mapped_ids,
            "steps": mapped_steps,
            "artifacts": [step["artifact"] for step in mapped_steps],
            "acceptance": acceptance,
            "estimated_total_lines": estimate,
        })

    uncovered_or_overlapped = [step_id for step_id, count in coverage.items() if count != 1]
    if uncovered_or_overlapped:
        raise RuntimeError(
            "INVALID_SUBTASK_BATCH: every plan step must be assigned exactly once; invalid coverage: "
            + ", ".join(sorted(uncovered_or_overlapped))
        )
    return steps, subtasks


def _render_batch_child_body(
    *, parent_id: str, sibling_refs: list[tuple[str, str]], subtask: dict[str, Any],
) -> str:
    lines = [
        f"Parent: `{parent_id}`",
        "",
        "Sibling subtasks:",
    ]
    lines.extend(f"- {title}" for task_id, title in sibling_refs if task_id != subtask["task_id"])
    lines.extend([
        "",
        "## Title",
        "",
        subtask["title"],
        "",
        "## Description",
        "",
        subtask["description"],
        "",
        "## Mapped Plan Steps",
        "",
    ])
    lines.extend(f"- {step['id']}. {step['title']} — `{step['artifact']}`" for step in subtask["steps"])
    lines.extend(["", "## Artifacts", ""])
    lines.extend(f"- `{artifact}`" for artifact in subtask["artifacts"])
    lines.extend(["", "## Scope", ""])
    lines.extend(
        f"{index}. `{step['artifact']}` — {step['title']}"
        for index, step in enumerate(subtask["steps"], 1)
    )
    lines.extend(["", "## Acceptance Criteria", ""])
    lines.extend(f"- {criterion}" for criterion in subtask["acceptance"])
    return "\n".join(lines)


def cmd_subtask_create_batch(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    root_id = _require_subtask_branch(root)
    family = task_family_files(root, root_id)
    children = _validate_family_tree(family, root_id)
    active_planners = [
        task_id for task_id, record in family.items()
        if task_id != root_id and record[0] == "active" and record[3] == "IN_PROGRESS"
        and _subtask_kind(record[2]) == "planning"
        and not children.get(task_id)
    ]
    if len(active_planners) != 1:
        raise RuntimeError("SUBTASK_PLANNER_REQUIRED: exactly one active planning child must run task:subtask-create-batch.")
    planner_id = active_planners[0]
    planner = family[planner_id]
    parent_id = planner[4]
    parent = family.get(parent_id)
    if not parent or parent[0] != "active" or parent[3] != "IN_PROGRESS":
        raise RuntimeError("SUBTASK_PARENT_NOT_IN_PROGRESS: planner parent must remain IN_PROGRESS in tasks/active/.")

    parent_header, _parent_body = split_header_body(parent[2])
    estimate_match = TASK_ESTIMATED_TOTAL_LINES_RE.search(parent_header)
    parent_estimate = int(estimate_match.group(1)) if estimate_match else None
    payload = _decode_subtask_batch(
        plan_file=args.plan_file,
        plan_json=args.plan_json,
        plan_base64=args.plan_base64,
        root=root,
        parent_estimate=parent_estimate,
    )
    steps, subtasks = _validate_subtask_batch_plan(payload, parent_estimate=parent_estimate)
    canonical = json.dumps(
        {"parent": parent_id, "planner": planner_id, "steps": steps, "subtasks": subtasks},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    batch_key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:SUBTASK_HASH_LENGTH]

    child_batches: dict[str, list[str]] = {}
    for task_id, record in family.items():
        if task_id == root_id or record[4] != parent_id or _subtask_planned_by(record[2]) != planner_id:
            continue
        key = _subtask_batch_key(record[2])
        if key:
            child_batches.setdefault(key, []).append(task_id)
    for existing_key, existing_ids in child_batches.items():
        declared_sizes = { _subtask_batch_size(family[task_id][2]) for task_id in existing_ids }
        if len(declared_sizes) != 1 or 0 in declared_sizes:
            raise RuntimeError(f"SUBTASK_BATCH_STATE_CONFLICT: batch {existing_key[:12]} has inconsistent metadata.")
        declared_size = next(iter(declared_sizes))
        if existing_key != batch_key and len(existing_ids) < declared_size:
            raise RuntimeError(
                f"SUBTASK_BATCH_INCOMPLETE_CONFLICT: batch {existing_key[:12]} is incomplete; replay its original plan before starting another batch."
            )
        if existing_key != batch_key:
            raise RuntimeError(
                f"SUBTASK_BATCH_ALREADY_CREATED: planning child {planner_id} already created a different complete batch. Finish it instead of adding another batch."
            )

    matching_ids = child_batches.get(batch_key, [])
    if matching_ids:
        if len(matching_ids) > len(subtasks) or any(_subtask_batch_size(family[task_id][2]) != len(subtasks) for task_id in matching_ids):
            raise RuntimeError("SUBTASK_BATCH_STATE_CONFLICT: replayed plan does not match the recorded batch size.")
        first_sequence = min(int(CHILD_TASK_ID_RE.fullmatch(task_id).group(2)) for task_id in matching_ids)
    else:
        first_sequence = _next_subtask_sequence(family)

    role = parse_header_field(parent_header, TASK_ROLE_HEADER_RE) or "developer"
    task_type = parse_header_field(parent_header, TASK_TYPE_HEADER_RE) or "improvement"
    expected: list[tuple[str, dict[str, Any], str]] = []
    sibling_refs: list[tuple[str, str]] = []
    for index, subtask in enumerate(subtasks):
        sequence = first_sequence + index
        if sequence > 99:
            _mark_max_subtask_stop(root, root_id, family)
            raise RuntimeError("MAX_SUBTASK_COUNT_ERROR: child sequence space is exhausted.")
        task_id = f"{root_id}-{sequence:02d}"
        entry = dict(subtask)
        entry["task_id"] = task_id
        child_key_payload = {
            "batch_key": batch_key,
            "parent": parent_id,
            "planner": planner_id,
            "index": index,
            "subtask": subtask,
        }
        creation_key = hashlib.sha256(
            json.dumps(child_key_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:SUBTASK_HASH_LENGTH]
        expected.append((task_id, entry, creation_key))
        sibling_refs.append((task_id, subtask["title"]))

    missing: list[tuple[str, dict[str, Any], str]] = []
    for task_id, subtask, creation_key in expected:
        existing = family.get(task_id)
        if existing:
            if (
                existing[4] != parent_id
                or _subtask_batch_key(existing[2]) != batch_key
                or _subtask_planned_by(existing[2]) != planner_id
                or _task_creation_key(existing[2]) != creation_key
            ):
                raise RuntimeError(f"SUBTASK_BATCH_ID_COLLISION: {task_id} is occupied by a different task record.")
            continue
        filename_title = re.sub(r"[^a-z0-9]+", "-", subtask["title"].lower()).strip("-")[:48].strip("-") or "subtask"
        filename = f"{task_id}-{task_type}-{parent_id}-{filename_title}.md"
        if (root / "tasks" / "todo" / filename).exists() or (root / "tasks" / "active" / filename).exists():
            raise RuntimeError(f"SUBTASK_BATCH_ID_COLLISION: refusing to overwrite '{filename}'.")
        missing.append((task_id, subtask, creation_key))

    if len(family) + len(missing) > SUBTASK_MAX_FAMILY_SIZE:
        _mark_max_subtask_stop(root, root_id, family)
        raise RuntimeError(
            f"MAX_SUBTASK_COUNT_ERROR: batch requires {len(missing)} more records; family hard limit is "
            f"{SUBTASK_MAX_FAMILY_SIZE} including the root. Root is locked for reviewer."
        )

    # Every validation, collision, and capacity check completes before the first task-file write.
    for task_id, subtask, creation_key in missing:
        body = _render_batch_child_body(parent_id=parent_id, sibling_refs=sibling_refs, subtask=subtask)
        text = _render_subtask_file(
            task_id=task_id,
            parent_id=parent_id,
            role=role,
            task_type=task_type,
            title=subtask["title"],
            objective=subtask["description"],
            artifacts=subtask["artifacts"],
            scopes=[step["title"] for step in subtask["steps"]],
            criteria=subtask["acceptance"],
            estimated_total_lines=subtask["estimated_total_lines"],
            creation_key=creation_key,
            subtask_kind="planned",
            batch_key=batch_key,
            batch_size=len(subtasks),
            planned_by=planner_id,
            body_override=body,
        )
        filename_title = re.sub(r"[^a-z0-9]+", "-", subtask["title"].lower()).strip("-")[:48].strip("-") or "subtask"
        child_path = root / "tasks" / "todo" / f"{task_id}-{task_type}-{parent_id}-{filename_title}.md"
        atomic_write_text(child_path, text)

    created = len(missing)
    print(f"[OK] Subtask batch {batch_key[:12]} reconciled: {len(subtasks)} work task(s), {created} newly created under {parent_id}.")
    return 0


def _subtask_leaf_ids(family: dict[str, tuple[str, Path, str, str, str]], children: dict[str, list[str]]) -> list[str]:
    return [task_id for task_id in family if is_child_task_id(task_id) and not children.get(task_id)]


def _finish_completed_containers(
    family: dict[str, tuple[str, Path, str, str, str]], children: dict[str, list[str]],
) -> bool:
    changed = False
    for task_id in sorted((key for key in family if is_child_task_id(key)), reverse=True):
        queue, path, text, state, _parent = family[task_id]
        child_ids = children.get(task_id, [])
        if state != "IN_PROGRESS" or not child_ids:
            continue
        if all(family[child][3] in ("SUBTASK_DONE", "PENDING_CHANGE", "DONE") for child in child_ids):
            header, body = split_header_body(text)
            atomic_write_text(path, set_header_line(header, "state", "SUBTASK_DONE") + body)
            family[task_id] = (queue, path, set_header_line(header, "state", "SUBTASK_DONE") + body, "SUBTASK_DONE", family[task_id][4])
            changed = True
    return changed


def _activate_subtask_ancestors(
    root: Path,
    root_id: str,
    family: dict[str, tuple[str, Path, str, str, str]],
    task_id: str,
) -> dict[str, tuple[str, Path, str, str, str]]:
    """Ensure a selected leaf's parent chain is IN_PROGRESS before resuming it."""
    chain: list[str] = []
    current = family[task_id][4]
    while current != root_id:
        chain.append(current)
        current = family[current][4]
    chain.reverse()
    for parent_id in chain:
        queue, path, text, state, parent_id_of_parent = family[parent_id]
        if state == "IN_PROGRESS" and queue == "active":
            continue
        if state != "READY" or queue != "todo":
            raise RuntimeError(f"SUBTASK_PARENT_NOT_IN_PROGRESS: cannot resume {task_id}; ancestor {parent_id} is {state}.")
        header, body = split_header_body(text)
        new_text = set_header_line(header, "state", "IN_PROGRESS")
        new_text = set_header_line(new_text, "branch", f"task/{root_id}") + body
        active_path = root / "tasks" / "active" / path.name
        atomic_write_text(active_path, new_text)
        path.unlink()
        family[parent_id] = ("active", active_path, new_text, "IN_PROGRESS", parent_id_of_parent)
    return family


def cmd_subtask_next(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    root_id = _require_subtask_branch(root)
    _ensure_unfinished_plan_child(root, root_id)
    family = task_family_files(root, root_id)
    children = _validate_family_tree(family, root_id)
    while _finish_completed_containers(family, children):
        family = task_family_files(root, root_id)
        children = _validate_family_tree(family, root_id)

    leaf_ids = _subtask_leaf_ids(family, children)
    active = [task_id for task_id in leaf_ids if family[task_id][3] == "IN_PROGRESS"]
    if len(active) > 1:
        raise RuntimeError("SUBTASK_STATE_CONFLICT: more than one child leaf is IN_PROGRESS; report this state for review.")
    selected = active[0] if active else None
    if selected is None:
        ready = [task_id for task_id in leaf_ids if family[task_id][3] == "READY"]
        if not ready:
            if len(family) == 1:
                print(f"NO_SUBTASKS: root task {root_id} has no child tasks.")
            else:
                print(f"ALL_SUBTASKS_DONE: all {len(family) - 1} child tasks are complete.")
            return 0
        selected = min(ready, key=lambda value: int(CHILD_TASK_ID_RE.fullmatch(value).group(2)))
        queue, path, text, _state, parent_id = family[selected]
        if queue != "todo":
            raise RuntimeError(f"INVALID_SUBTASK_QUEUE: READY child {selected} must be in tasks/todo/.")
        family = _activate_subtask_ancestors(root, root_id, family, selected)
        queue, path, text, _state, parent_id = family[selected]
        header, body = split_header_body(text)
        new_text = set_header_line(header, "state", "IN_PROGRESS")
        new_text = set_header_line(new_text, "branch", f"task/{root_id}") + body
        active_path = root / "tasks" / "active" / path.name
        # Write the complete destination first. If the process stops before source
        # removal, the next child command recognizes and reconciles this exact pair.
        atomic_write_text(active_path, new_text)
        path.unlink()
        family[selected] = ("active", active_path, new_text, "IN_PROGRESS", parent_id)
    print(f"[SUBTASK {selected}] Parent: {family[selected][4]} | State: IN_PROGRESS")
    print(family[selected][2], end="" if family[selected][2].endswith("\n") else "\n")
    return 0


def cmd_subtask_done(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    root_id = _require_subtask_branch(root)
    task_id = args.task_id.strip()
    if not is_child_task_id(task_id) or root_task_id(task_id) != root_id:
        raise RuntimeError("SUBTASK_ID_REQUIRED: pass a child ID from the current root task family.")
    family = task_family_files(root, root_id)
    children = _validate_family_tree(family, root_id)
    record = family.get(task_id)
    if not record or record[0] != "active":
        raise RuntimeError(f"Subtask {task_id} must be active before completion.")
    if record[3] == "SUBTASK_DONE":
        print(f"[OK] Subtask {task_id} is already SUBTASK_DONE.")
        return 0
    if record[3] != "IN_PROGRESS":
        raise RuntimeError(f"Invalid subtask transition {record[3]} -> SUBTASK_DONE for {task_id}.")
    summary = str(args.summary or "").strip()
    kind = _subtask_kind(record[2])
    plan_trigger = _subtask_plan_trigger(record[2]) if kind == "planning" else ""
    planned_work = [
        child_id for child_id, child in family.items()
        if child_id != task_id and child[4] == record[4] and _subtask_planned_by(child[2]) == task_id
    ] if kind == "planning" else []
    if summary:
        if kind != "planning" or not summary.startswith("NO_SPLIT_REQUIRED:"):
            raise RuntimeError("SUBTASK_SUMMARY_NOT_ALLOWED: only a planning child may record NO_SPLIT_REQUIRED: <reason>.")
        if plan_trigger == "verify_failures":
            raise RuntimeError(
                "NO_SPLIT_FORBIDDEN_AFTER_FAILURES: this planning child was triggered by repeated verification failures; "
                "split the remaining work into 2-10 smaller subtasks via `npm run task:subtask-create-batch` before resuming edits."
            )
        if planned_work:
            raise RuntimeError("SUBTASK_SPLIT_ALREADY_CREATED: a planning child with a batch cannot record NO_SPLIT_REQUIRED.")
        _validate_worker_text(summary, "--summary", max_length=400)
        if len(summary.partition(":")[2].strip()) < 12:
            raise RuntimeError("NO_SPLIT_REASON_REQUIRED: provide a concrete explanation after NO_SPLIT_REQUIRED:.")
    elif kind == "planning":
        if not planned_work:
            if plan_trigger == "verify_failures":
                raise RuntimeError(
                    "PLANNING_CHILD_OUTCOME_REQUIRED: create one validated batch with `npm run task:subtask-create-batch` "
                    "(NO_SPLIT_REQUIRED is disabled for failure-triggered planners)."
                )
            raise RuntimeError("PLANNING_CHILD_OUTCOME_REQUIRED: create one batch or record NO_SPLIT_REQUIRED: <reason>.")
        batch_groups: dict[str, list[str]] = {}
        for child_id in planned_work:
            batch_groups.setdefault(_subtask_batch_key(family[child_id][2]), []).append(child_id)
        for batch_key, batch_ids in batch_groups.items():
            sizes = {_subtask_batch_size(family[child_id][2]) for child_id in batch_ids}
            if len(sizes) != 1 or 0 in sizes or len(batch_ids) != next(iter(sizes)):
                raise RuntimeError(f"SUBTASK_BATCH_INCOMPLETE: replay batch {batch_key[:12]} before completing its planner.")
    open_children = [
        child for child in _descendant_task_ids(children, task_id)
        if family[child][3] not in ("SUBTASK_DONE", "PENDING_CHANGE", "DONE")
    ]
    if open_children:
        raise RuntimeError(f"SUBTASK_HAS_OPEN_CHILDREN: complete descendants first: {', '.join(open_children)}.")
    header, body = split_header_body(record[2])
    new_text = set_header_line(header, "state", "SUBTASK_DONE") + body
    if summary:
        new_text = new_text.rstrip() + "\n\n## Completion Summary\n\n" + summary + "\n"
    atomic_write_text(record[1], new_text)
    print(f"[OK] Subtask {task_id} -> SUBTASK_DONE.")
    return 0


def cmd_claim(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    base = hc.resolve_default_base_branch(root, args.base_branch)
    task_id = require_root_task_id(args.task_id.strip(), "claim")
    branch = current_branch(root)

    if branch != base:
        raise RuntimeError(f"claim must run on '{base}' (currently on '{branch}').")
    _cleanup_stale_task_temps(root, task_id)
    dirty = status_porcelain(root)
    if dirty:
        _assert_transition_recovery_changes(root, task_id)
    _recover_interrupted_subtask_moves(root, task_id)

    found = find_task_file(root, task_id, queues=("todo", "active"))
    if not found:
        raise RuntimeError(f"Task {task_id} not found in tasks/todo/ or tasks/active/.")
    queue, src_path = found
    root_queue = queue
    fname = src_path.name
    branch_name = f"task/{task_id}"

    if git(root, "rev-parse", "--verify", "--quiet", branch_name, check=False).returncode == 0:
        raise RuntimeError(f"Branch '{branch_name}' already exists; check out or resolve it before re-claiming.")

    head_subject = git(root, "log", "-1", "--format=%s").stdout.strip()
    text = src_path.read_text(encoding="utf-8")
    header, body = split_header_body(text)
    st_m = re.search(r"^- state:\s*(\S+)", header, re.MULTILINE)
    state = st_m.group(1) if st_m else ""
    if queue == "active" and state == "IN_PROGRESS" and not dirty and head_subject.startswith(
        f"task({task_id})[ops]: claim {task_id} -> IN_PROGRESS"
    ):
        git(root, "checkout", "-b", branch_name)
        hc.set_branch_base_branch(root, branch_name, base)
        print(f"[OK] Resumed completed claim for {task_id} and switched to branch '{branch_name}'.")
        return 0
    if (queue == "todo" and state != "READY") or (queue == "active" and state not in ("READY", "IN_PROGRESS")):
        raise RuntimeError(f"Task {task_id} is '{state}' in tasks/{queue}/; claim cannot safely resume it.")

    if queue == "todo":
        unmet = [dep for dep in parse_depends_on(header) if not is_dependency_satisfied(root, dep)]
        if unmet:
            raise RuntimeError(f"Task {task_id} has unmet dependencies: {', '.join(unmet)}")

    # 1. Atomically move todo -> active on integration branch
    (root / "tasks" / "active").mkdir(parents=True, exist_ok=True)
    dst_rel = f"tasks/active/{fname}"
    src_rel = f"tasks/{queue}/{fname}"
    dst_path = root / dst_rel
    if queue != "active":
        atomic_move_task(src_path, dst_path)
    dst_header, dst_body = split_header_body(dst_path.read_text(encoding="utf-8"))
    new_header = set_header_line(dst_header, "state", "IN_PROGRESS")
    new_header = set_header_line(new_header, "branch", branch_name)
    new_header = set_header_line(new_header, "blocker", None)
    atomic_write_text(dst_path, new_header + dst_body)

    # Requeued nested families start with every child READY. Keep container
    # parents IN_PROGRESS so a later `subtask-next` can resume a nested leaf.
    family = task_family_files(root, task_id)
    children = _validate_family_tree(family, task_id)
    for child_id in _descendant_task_ids(children, task_id):
        if not children.get(child_id):
            continue
        queue, child_path, child_text, child_state, _parent = family[child_id]
        if queue == "active" and child_state == "IN_PROGRESS":
            continue
        if child_state != "READY" or queue != "todo":
            raise RuntimeError(
                f"INVALID_REQUEUED_SUBTASK_STATE: nested container {child_id} must be READY in tasks/todo/."
            )
        child_header, child_body = split_header_body(child_text)
        active_child_text = set_header_line(child_header, "state", "IN_PROGRESS")
        active_child_text = set_header_line(active_child_text, "branch", branch_name) + child_body
        active_child_path = root / "tasks" / "active" / child_path.name
        atomic_write_text(active_child_path, active_child_text)
        child_path.unlink()

    # 2. Update live dashboards on integration branch
    update_root_md(
        root,
        task_id,
        old_queue=root_queue,
        new_queue="active",
        filename=fname,
        state_label=f"`IN_PROGRESS` (branch `{branch_name}`)",
    )
    update_kanban_row(
        root,
        task_id,
        new_state="IN_PROGRESS",
        new_review=None,
        new_rel_path=dst_rel,
    )
    update_status_md(
        root,
        old_rel=src_rel,
        new_rel=dst_rel,
        status_line=f"RUNNING — `{task_id}` claimed on branch `{branch_name}`",
        current_task_line=f"[`{task_id}`](../{dst_rel}) on branch `{branch_name}`",
    )

    # 3. Commit claim on integration branch (git mv already staged the src_rel deletion)
    to_stage = _task_queue_pathspecs(
        root,
        {fname, *(record[1].name for child_id, record in family.items() if child_id != task_id)},
    )
    for f in ("tasks/ROOT.md", "ops/KANBAN.md", "ops/STATUS.md"):
        if (root / f).exists():
            to_stage.add(f)
    head_subject = git(root, "log", "-1", "--format=%s").stdout.strip()
    claim_commit_done = head_subject.startswith(f"task({task_id})[ops]: claim {task_id} -> IN_PROGRESS")
    if not claim_commit_done or dirty:
        git(root, "add", "-A", "--", *sorted(to_stage))
        git(root, "commit", "-m", f"task({task_id})[ops]: claim {task_id} -> IN_PROGRESS (branch {branch_name})")

    # 4. Create & checkout feature branch from the claim commit
    git(root, "checkout", "-b", branch_name)
    hc.set_branch_base_branch(root, branch_name, base)
    print(f"[OK] Claimed {task_id} on '{base}' ({dst_rel}) and switched to branch '{branch_name}'.")
    return 0


def _revert_unauthorized_frozen_tests(root: Path, task_rel: str) -> list[str]:
    """Revert modified existing test files under src/ not pre-authorized in HEAD's allowed_test_edits."""
    head_proc = git(root, "show", f"HEAD:{task_rel}", check=False)
    head_allowed: list[str] = []
    if head_proc.returncode == 0:
        head_hdr, _ = split_header_body(head_proc.stdout)
        head_allowed = parse_allowed_test_edits(head_hdr)

    diff_proc = git(root, "diff", "--name-only", "--diff-filter=M", "HEAD", "--", "src/", check=False)
    if diff_proc.returncode != 0:
        return []

    reverted: list[str] = []
    for line in diff_proc.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if not rel or not TEST_FILE_RE.search(rel):
            continue
        if path_matches_allowed(rel, head_allowed):
            continue
        git(root, "checkout", "HEAD", "--", rel)
        reverted.append(rel)
    return reverted


def cmd_block(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    task_id = require_root_task_id(args.task_id.strip(), "block")
    expected_branch = f"task/{task_id}"
    branch = current_branch(root)

    if branch != expected_branch:
        raise RuntimeError(f"block must run on feature branch '{expected_branch}' (currently on '{branch}').")
    _cleanup_stale_task_temps(root, task_id)
    blocker = args.blocker.strip()
    if not blocker:
        raise RuntimeError("--blocker must be a non-empty reason (e.g. 'FROZEN_TEST_CONFLICT ...').")

    assert_no_global_edits_on_feature_branch(root)

    found = find_task_file(root, task_id, queues=("active", "todo"))
    if not found:
        raise RuntimeError(f"Task {task_id} not found in tasks/active/ or tasks/todo/.")
    queue, task_path = found
    task_rel = f"tasks/{queue}/{task_path.name}"
    _recover_interrupted_subtask_moves(root, task_id)
    family = task_family_files(root, task_id)
    _validate_family_tree(family, task_id)

    # Revert any unauthorized frozen-test edits under src/ so BLOCKED WIP commits
    # never trip FROZEN_TEST_ASSERT_MODIFIED while preserving valid src/ WIP.
    reverted_tests = _revert_unauthorized_frozen_tests(root, task_rel)
    if reverted_tests:
        print(
            "[INFO] Reverted unauthorized frozen-test edit(s) before BLOCKED WIP commit: "
            + ", ".join(reverted_tests)
        )

    orig_text = task_path.read_text(encoding="utf-8")
    ledger_dir = Path(args.ledger_dir) if getattr(args, "ledger_dir", "") else (root / ".supervisor" / "ledger")
    trigger = str(getattr(args, "trigger", "manual_block") or "manual_block")
    metrics = trt.collect_blocked_task_metrics(
        root=root,
        task_id=task_id,
        task_rel=task_rel,
        task_text=orig_text,
        blocker=blocker,
        trigger=trigger,
        ledger_dir=ledger_dir,
    )

    header, body = split_header_body(orig_text)
    new_header = set_header_line(header, "state", "BLOCKED")
    new_header = set_header_line(new_header, "blocker", blocker)
    if args.test_changes:
        new_header = set_header_line(new_header, "test_changes", args.test_changes.strip())
    # Strip any lingering aborted Completion Record or prior Block Metrics before recording fresh Block Metrics
    body_clean = re.sub(r"\n## (?:Completion Record|Block Metrics)\b.*\Z", "", body, flags=re.DOTALL)
    metrics_block = trt.format_block_metrics_markdown(metrics)
    atomic_write_text(task_path, new_header + body_clean.rstrip() + "\n" + metrics_block)

    # Stage task file + any in-scope deliverable and topic doc changes
    cfg = hc.load_harness_config(root)
    stage_targets = _task_queue_pathspecs(root, {record[1].name for record in family.values()})
    for p in changed_paths(root):
        if cfg.is_deliverable_path(p) or cfg.is_doc_path(p):
            stage_targets.add(p)
    try:
        git(root, "add", "-A", "--", *sorted(stage_targets))
        short_reason = blocker.splitlines()[0][:72]
        git(root, "commit", "-m", f"task({task_id})[ops]: WIP BLOCKED — {short_reason}")
    except Exception:
        git(root, "reset", "HEAD", check=False)
        atomic_write_text(task_path, orig_text)
        raise

    trt.append_blocked_task_metrics(metrics, ledger_dir=ledger_dir)
    if not args.stay:
        base = hc.resolve_default_base_branch(root, args.base_branch)
        git(root, "checkout", base)
        print(f"[OK] Committed BLOCKED WIP on '{expected_branch}' and returned to clean '{base}'.")
    else:
        print(f"[OK] Committed BLOCKED WIP on '{expected_branch}'.")
    return 0


PLACEHOLDER_TRACE_RE = re.compile(r"^(?:none|n/?a|tbd|todo|-|\.+)$", re.IGNORECASE)


def count_scope_items(task_text: str) -> int:
    """Count numbered items (`1. ...`) inside the task's `## Scope` section."""
    m = re.search(r"^##\s+Scope\b.*$", task_text, re.MULTILINE)
    if not m:
        return 0
    rest = task_text[m.end():]
    next_heading = re.search(r"^##\s+", rest, re.MULTILINE)
    scope_block = rest[:next_heading.start()] if next_heading else rest
    return len(re.findall(r"^\s*\d+\.\s+\S", scope_block, re.MULTILINE))


def format_traceability_table(raw: str, *, min_rows: int = 1) -> list[str]:
    """Validate and format `--traceability` into a Markdown Requirement Traceability table."""
    text = (raw or "").strip()
    if not text or PLACEHOLDER_TRACE_RE.match(text) or len(text) < 10:
        raise RuntimeError(
            "--traceability is required and must map every Scope/AC item "
            "(format: 'Scope#1 :: ProdFile.method :: TestFile.method (asserts X); ...')."
        )

    raw_rows = [r.strip() for r in re.split(r"[\r\n;]+", text) if r.strip()]
    parsed: list[tuple[str, str, str]] = []
    for row in raw_rows:
        # Skip markdown table header/divider lines if the caller pasted a raw table
        if re.match(r"^\|?\s*-+\s*\|", row):
            continue
        cleaned = row.strip("|").strip()
        if not cleaned:
            continue
        if "::" in cleaned:
            parts = [p.strip() for p in cleaned.split("::", 2)]
        elif "|" in cleaned:
            parts = [p.strip() for p in cleaned.split("|", 2)]
        else:
            parts = [cleaned, "", ""]
        if len(parts) == 2:
            parts.append("")
        if parts[0].lower() in ("req", "requirement"):
            continue
        parsed.append((parts[0], parts[1] or "—", parts[2] or "—"))

    if not parsed:
        raise RuntimeError(
            "--traceability produced 0 requirement rows "
            "(format: 'Scope#1 :: ProdFile.method :: TestFile.method (asserts X); ...')."
        )

    required_rows = max(1, min_rows)
    if len(parsed) < required_rows:
        raise RuntimeError(
            f"--traceability has only {len(parsed)} row(s), but this task has at least "
            f"{required_rows} Scope items; map each Scope item on its own ';'-separated row "
            f"('Scope#1 :: ProdFile.method :: TestFile.method (asserts X); Scope#2 :: ...')."
        )

    lines = [
        "",
        "### Requirement Traceability",
        "",
        "| Requirement | Production (File / Method) | Test & Key Assertion |",
        "|---|---|---|",
    ]
    for req, prod, test_desc in parsed:
        lines.append(
            f"| {req.replace('|', '/')} | {prod.replace('|', '/')} | {test_desc.replace('|', '/')} |"
        )
    return lines


SUBMIT_VERIFY_NONCE_ENV = "TASK_CLI_VERIFY_NONCE"
SUBMIT_VERIFY_TTL_SECONDS = 120
TOOLCHAIN_WATCH_FILES = frozenset({
    "package.json",
    "package-lock.json",
    "eslint.config.js",
    "jest.config.js",
    ".forceignore",
    "sfdx-project.json",
})
TOOLCHAIN_WATCH_PREFIXES = ("scripts/", "knowledge/")


def _has_dirty_toolchain_files(root: Path) -> bool:
    cfg = hc.load_harness_config(root)
    return any(cfg.is_toolchain_watch_path(p) for p in changed_paths(root))


def _snapshot_code_files(root: Path) -> list[tuple[str, str, str]]:
    """Return a deterministic content snapshot of all dirty deliverable files."""
    cfg = hc.load_harness_config(root)
    snap: list[tuple[str, str, str]] = []
    for rel in changed_paths(root):
        if not cfg.is_deliverable_path(rel):
            continue
        full = root / rel
        if full.is_symlink():
            snap.append((rel, "SYMLINK", str(os.readlink(full))))
        elif full.is_file():
            digest = hashlib.sha256(full.read_bytes()).hexdigest()
            snap.append((rel, "FILE", digest))
        elif not full.exists():
            snap.append((rel, "DELETED", ""))
        else:
            snap.append((rel, "OTHER", ""))
    return snap


def _write_submit_verify_receipt(
    root: Path,
    *,
    task_id: str,
    branch: str,
    verify_token: str,
    expected_code_snapshot: list[tuple[str, str, str]],
) -> tuple[Path, str] | None:
    """Write a single-use, tree-bound receipt in .supervisor/ for pre-commit deduplication.

    Returns (receipt_path, nonce) only when the staged index contains exclusively deliverable
    files (from `harness.json`) matching the exact pre-verify snapshot and no toolchain/config
    files are dirty.
    """
    cfg = hc.load_harness_config(root)
    if not verify_token or _has_dirty_toolchain_files(root):
        return None
    if _snapshot_code_files(root) != expected_code_snapshot:
        return None

    deliverable_specs = list(cfg.deliverable_dirs)
    unstaged_code = [
        line.strip()
        for line in (
            git(root, "diff", "--name-only", "--", *deliverable_specs, check=False).stdout.splitlines()
            if deliverable_specs
            else []
        )
        if line.strip()
    ]
    if unstaged_code:
        return None

    staged_files = sorted(
        line.strip().replace("\\", "/")
        for line in git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMRD").stdout.splitlines()
        if line.strip()
    )
    if not staged_files or any(not cfg.is_deliverable_path(p) for p in staged_files):
        return None

    head_sha = git(root, "rev-parse", "HEAD").stdout.strip()
    staged_tree = git(root, "write-tree").stdout.strip()
    if not head_sha or not staged_tree:
        return None

    nonce = secrets.token_hex(16)
    now_epoch = time.time()
    payload = {
        "version": 1,
        "nonce": nonce,
        "branch": branch,
        "task_id": task_id,
        "head_sha": head_sha,
        "staged_tree": staged_tree,
        "staged_files": staged_files,
        "verify_token": verify_token,
        "created_at_epoch": now_epoch,
        "expires_at_epoch": now_epoch + SUBMIT_VERIFY_TTL_SECONDS,
    }
    sup_dir = root / ".supervisor"
    sup_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = sup_dir / f"submit-verify-{nonce}.json"
    receipt_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return receipt_path, nonce


def cmd_submit(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    task_id = require_root_task_id(args.task_id.strip(), "submit")
    expected_branch = f"task/{task_id}"
    branch = current_branch(root)

    if branch != expected_branch:
        raise RuntimeError(f"submit must run on feature branch '{expected_branch}' (currently on '{branch}').")
    _cleanup_stale_task_temps(root, task_id)

    assert_no_global_edits_on_feature_branch(root)

    found = find_task_file(root, task_id, queues=("active",))
    if not found:
        raise RuntimeError(f"Task {task_id} not found in tasks/active/ (claim it on master first).")
    _q, task_path = found
    task_rel = f"tasks/active/{task_path.name}"

    # Validate traceability early before running expensive verify
    orig_text = task_path.read_text(encoding="utf-8")
    _recover_interrupted_subtask_moves(root, task_id)
    family = task_family_files(root, task_id)
    children = _validate_family_tree(family, task_id)
    while _finish_completed_containers(family, children):
        family = task_family_files(root, task_id)
        children = _validate_family_tree(family, task_id)
    descendant_ids = _descendant_task_ids(children, task_id)
    open_children = [
        child_id for child_id in descendant_ids
        if family[child_id][3] not in ("SUBTASK_DONE", "PENDING_CHANGE")
    ]
    if open_children:
        raise RuntimeError(
            "OPEN_SUBTASKS: complete every child before submitting the root task: "
            + ", ".join(open_children)
            + ". Continue only on this task family: run `task:subtask-next`, finish the printed leaf with "
            "`task:subtask-done`, and repeat. Submit the root only when no open descendants remain."
        )
    original_child_texts = {child_id: family[child_id][2] for child_id in descendant_ids}
    scope_count = count_scope_items(orig_text)
    min_trace_rows = min(scope_count, 3) if scope_count >= 2 else 1
    trace_lines = format_traceability_table(args.traceability, min_rows=min_trace_rows)

    ledger_dir = Path(args.ledger_dir) if args.ledger_dir else (root / ".supervisor" / "ledger")

    cfg = hc.load_harness_config(root)
    verify_token = ""
    verified_code_snapshot: list[tuple[str, str, str]] | None = None
    if not args.skip_verify:
        pre_verify_snapshot = _snapshot_code_files(root)
        verify_cmd = cfg.resolve_verify_command()
        run_cmd(verify_cmd, cwd=root, check=True)
        post_verify_snapshot = _snapshot_code_files(root)
        if post_verify_snapshot == pre_verify_snapshot:
            verified_code_snapshot = post_verify_snapshot
        verify_cmd_label = (
            "npm run verify"
            if (verify_cmd and "npm" in Path(verify_cmd[0]).name.lower() and "verify" in verify_cmd)
            else "python scripts/verify.py"
        )
        # Stamp the verified PASS into the active session ledger NOW
        # (before our internal `git commit` triggers `scripts/githooks/pre-commit` -> `verify:ledger`,
        # because PostToolUse only fires after the entire `task:submit` command exits).
        active_sid, _existing = tl.load_latest_session(ledger_dir=ledger_dir, max_age_minutes=180)
        verify_entry = tl.append_entry(
            session_id=active_sid or "task-cli",
            event_name="PostToolUse",
            tool_name="run_shell_command",
            tool_input={"command": verify_cmd_label},
            tool_response={"exit_code": 0, "output": f"task-cli submit verified: {verify_cmd_label} exit 0"},
            status_override="PASS",
            ledger_dir=ledger_dir,
        )
        verify_token = str(verify_entry.get("token") or "")

    # 1. Update task record with Completion Record & PENDING_CHANGE before committing
    header, body = split_header_body(orig_text)
    new_header = set_header_line(header, "state", "PENDING_CHANGE")
    new_header = set_header_line(new_header, "review", "ASYNC_REVIEW_DO_NOT_STOP")
    new_header = set_header_line(new_header, "blocker", None)
    if args.test_changes:
        new_header = set_header_line(new_header, "test_changes", args.test_changes.strip())

    ev_rows = collect_session_evidence_rows(ledger_dir, root=root)
    record_lines = [
        "",
        "## Completion Record",
        "",
        f"- completed_at: {now_iso()}",
        f"- summary: {args.summary.strip()}",
        f"- sources_used: {args.sources.strip()}",
        f"- limitations: {(args.limitations or 'none').strip()}",
    ]
    if args.test_changes:
        record_lines.append(f"- test_changes: {args.test_changes.strip()}")
    if ev_rows:
        record_lines.append("- tool_evidence:")
        record_lines.extend(ev_rows)
    record_lines.extend(trace_lines)
    record_block = "\n".join(record_lines) + "\n"

    # Replace existing Completion Record (or stale Block Metrics) if re-submitting, else append
    body_clean = re.sub(r"\n## (?:Completion Record|Block Metrics)\b.*\Z", "", body, flags=re.DOTALL)
    for child_id in descendant_ids:
        child_queue, child_path, child_text, child_state, _parent = family[child_id]
        if child_state not in ("SUBTASK_DONE", "PENDING_CHANGE"):
            raise RuntimeError(f"OPEN_SUBTASKS: child {child_id} is {child_state}, so the root cannot be submitted.")
        child_header, child_body = split_header_body(child_text)
        child_header = set_header_line(child_header, "state", "PENDING_CHANGE")
        child_header = set_header_line(child_header, "review", "ASYNC_REVIEW_DO_NOT_STOP")
        child_header = set_header_line(child_header, "branch", expected_branch)
        child_header = set_header_line(child_header, "blocker", None)
        child_body = re.sub(r"\n## (?:Completion Record|Block Metrics)\b.*\Z", "", child_body, flags=re.DOTALL)
        child_record = (
            "\n## Completion Record\n\n"
            f"- completed_at: {now_iso()}\n"
            f"- summary: Completed as part of root task {task_id}.\n"
            f"- sources_used: {args.sources.strip()}\n"
            "- limitations: none\n"
        )
        atomic_write_text(child_path, child_header + child_body.rstrip() + "\n" + child_record)
    atomic_write_text(task_path, new_header + body_clean.rstrip() + "\n" + record_block)

    # 2. Create separate typed commits by category (rollback task_path if any commit fails)
    dirty = changed_paths(root)
    code_files = [p for p in dirty if cfg.is_deliverable_path(p)]
    doc_files = [p for p in dirty if cfg.is_doc_path(p)]

    task_committed = False
    try:
        if code_files:
            git(root, "add", "-A", "--", *code_files)
            receipt_info: tuple[Path, str] | None = None
            if verify_token and verified_code_snapshot is not None:
                receipt_info = _write_submit_verify_receipt(
                    root,
                    task_id=task_id,
                    branch=expected_branch,
                    verify_token=verify_token,
                    expected_code_snapshot=verified_code_snapshot,
                )
            try:
                if receipt_info is not None:
                    commit_env = os.environ.copy()
                    commit_env[SUBMIT_VERIFY_NONCE_ENV] = receipt_info[1]
                    git(root, "commit", "-m", f"task({task_id})[code]: {args.summary.strip()}", env=commit_env)
                else:
                    git(root, "commit", "-m", f"task({task_id})[code]: {args.summary.strip()}")
            finally:
                if receipt_info is not None:
                    receipt_info[0].unlink(missing_ok=True)
        if doc_files:
            git(root, "add", "-A", "--", *doc_files)
            git(root, "commit", "-m", f"task({task_id})[docs]: {args.summary.strip()}")

        ops_task_paths = _task_queue_pathspecs(
            root,
            {task_path.name, *(family[child_id][1].name for child_id in descendant_ids)},
        )
        git(root, "add", "-A", "--", *sorted(ops_task_paths))
        git(root, "commit", "-m", f"task({task_id})[ops]: submit {task_id} -> PENDING_CHANGE")
        task_committed = True
    except Exception:
        git(root, "reset", "HEAD", check=False)
        if not task_committed:
            atomic_write_text(task_path, orig_text)
            for child_id, child_text in original_child_texts.items():
                atomic_write_text(family[child_id][1], child_text)
        raise

    if status_porcelain(root):
        raise RuntimeError(
            "Unexpected remaining uncommitted files after submit:\n" + "\n".join(status_porcelain(root))
        )

    trt.reset_task_runs(task_id, ledger_dir=ledger_dir)

    if not args.stay:
        base = hc.resolve_default_base_branch(root, args.base_branch)
        git(root, "checkout", base)
        print(f"[OK] Submitted {task_id} on '{expected_branch}' and returned to clean '{base}'.")
    else:
        print(f"[OK] Submitted {task_id} on '{expected_branch}'.")
    return 0


def unblock_met_dependents(root: Path) -> list[str]:
    """Promote BLOCKED tasks in tasks/todo/ whose depends_on are all met -> READY."""
    unblocked: list[str] = []
    todo_dir = root / "tasks" / "todo"
    if not todo_dir.exists():
        return unblocked
    for md in sorted(todo_dir.glob("*.md")):
        candidate_id = task_id_from_filename(md.name)
        if not candidate_id or is_child_task_id(candidate_id):
            continue
        text = md.read_text(encoding="utf-8")
        header, body = split_header_body(text)
        st_m = re.search(r"^- state:\s*(\S+)", header, re.MULTILINE)
        if not st_m or st_m.group(1) != "BLOCKED":
            continue
        # Never auto-unblock tasks that carry an explicit technical/tool blocker
        if BLOCKER_RE.search(header):
            continue
        deps = parse_depends_on(header)
        if not deps:
            continue
        if all(is_dependency_satisfied(root, d) for d in deps):
            tid = candidate_id
            new_header = set_header_line(header, "state", "READY")
            md.write_text(new_header + body, encoding="utf-8")
            update_kanban_row(
                root,
                tid,
                new_state="READY",
                new_review=None,
                new_rel_path=f"tasks/todo/{md.name}",
            )
            update_root_md(
                root,
                tid,
                old_queue="todo",
                new_queue="todo",
                filename=md.name,
                state_label="**`READY`**",
            )
            unblocked.append(tid)
    return unblocked


def cmd_accept(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    base = hc.resolve_default_base_branch(root, args.base_branch)
    task_id = require_root_task_id(args.task_id.strip(), "accept")
    branch_name = f"task/{task_id}"

    if current_branch(root) != base:
        raise RuntimeError(f"accept must run on '{base}' (currently on '{current_branch(root)}').")
    _cleanup_stale_task_temps(root, task_id)
    review_val = args.review
    new_state = "DONE" if review_val == "ACCEPTED" else "PENDING_CHANGE"
    branch_exists = git(root, "rev-parse", "--verify", "--quiet", branch_name, check=False).returncode == 0
    found = find_task_file(root, task_id, queues=("todo", "active", "done"))
    if not branch_exists:
        if found and found[0] == "done":
            header, _body = split_header_body(found[1].read_text(encoding="utf-8"))
            if parse_header_field(header, TASK_STATE_HEADER_RE) == new_state and parse_header_field(header, re.compile(r"^- review:\s*(\S+)\s*$", re.MULTILINE)) == review_val:
                print(f"[OK] Task {task_id} is already {new_state}/{review_val}.")
                return 0
        raise RuntimeError(f"Branch '{branch_name}' does not exist.")

    dirty = status_porcelain(root)
    branch_is_merged = git(root, "merge-base", "--is-ancestor", branch_name, "HEAD", check=False).returncode == 0
    if found and found[0] == "done" and not dirty:
        root_header, _ = split_header_body(found[1].read_text(encoding="utf-8"))
        root_state = parse_header_field(root_header, TASK_STATE_HEADER_RE)
        root_review = parse_header_field(root_header, re.compile(r"^- review:\s*(\S+)\s*$", re.MULTILINE))
        family_now = task_family_files(root, task_id)
        children_now = _validate_family_tree(family_now, task_id)
        descendants_now = _descendant_task_ids(children_now, task_id)
        if (
            root_state == new_state
            and root_review == review_val
            and all(
                family_now[child][0] == "done"
                and family_now[child][3] == new_state
                and parse_header_field(split_header_body(family_now[child][2])[0], re.compile(r"^- review:\s*(\S+)\s*$", re.MULTILINE)) == review_val
                for child in descendants_now
            )
        ):
            git(root, "branch", "-d", branch_name)
            trt.reset_task_runs(task_id, ledger_dir=root / ".supervisor" / "ledger")
            print(f"[OK] Task {task_id} was already closed as {new_state}/{review_val}; deleted '{branch_name}'.")
            return 0
        if root_state == "DONE" and root_review == "ACCEPTED" and review_val != "ACCEPTED":
            raise RuntimeError(f"TASK_ALREADY_ACCEPTED: {task_id} cannot be downgraded from DONE/ACCEPTED.")
    if dirty:
        if not branch_is_merged:
            raise RuntimeError("Working tree is not clean before the task branch merge.")
        _assert_transition_recovery_changes(root, task_id)
    elif not branch_is_merged:
        git(root, "merge", "--no-ff", branch_name, "-m", f"merge({branch_name}): accept {task_id}")

    # The merge commit is the recovery base. Reapplying these idempotent file
    # transitions completes an interrupted accept without touching another task.
    family = task_family_files(root, task_id)
    children = _validate_family_tree(family, task_id)
    descendant_ids = _descendant_task_ids(children, task_id)
    unfinished = [child for child in descendant_ids if family[child][3] not in ("SUBTASK_DONE", "PENDING_CHANGE", "DONE")]
    if unfinished:
        raise RuntimeError("OPEN_SUBTASKS: cannot accept a root with unfinished children: " + ", ".join(unfinished))
    found = find_task_file(root, task_id, queues=("todo", "active", "done"))
    if not found:
        raise RuntimeError(f"Task {task_id} not found after merging '{branch_name}'.")
    old_queue, task_path = found
    fname = task_path.name
    old_rel = f"tasks/{old_queue}/{fname}"
    done_rel = f"tasks/done/{fname}"
    all_ids = [task_id, *descendant_ids]
    stage_paths: set[str] = _task_queue_pathspecs(root, {family[item][1].name for item in all_ids})
    stage_paths.update({"tasks/ROOT.md", "ops/KANBAN.md", "ops/STATUS.md"})
    for family_id in all_ids:
        queue, path, text, _state, _parent = family[family_id]
        old_path = f"tasks/{queue}/{path.name}"
        done_path = root / "tasks" / "done" / path.name
        if queue != "done":
            atomic_move_task(path, done_path)
        new_text = _set_task_fields(
            text,
            state=new_state,
            review=review_val,
            branch=None,
            blocker=None,
        )
        atomic_write_text(done_path, new_text)
        stage_paths.add(old_path)
        stage_paths.add(f"tasks/done/{path.name}")

    update_root_md(
        root,
        task_id,
        old_queue="active",
        new_queue="done",
        filename=fname,
        state_label=f"`{new_state}` / `{review_val}`",
    )
    update_kanban_row(
        root,
        task_id,
        new_state=new_state,
        new_review=review_val,
        new_rel_path=done_rel,
    )
    unblocked = unblock_met_dependents(root)
    unblock_note = f"; unblocked: {', '.join(unblocked)}" if unblocked else ""
    update_status_md(
        root,
        old_rel=old_rel,
        new_rel=done_rel,
        status_line=f"READY — merged `{task_id}` (`{new_state}` / `{review_val}`{unblock_note})",
        current_task_line="none",
    )

    stage_paths.update({done_rel, "tasks/ROOT.md", "ops/KANBAN.md", "ops/STATUS.md"})
    for uid in unblocked:
        uf = find_task_file(root, uid, queues=("todo",))
        if uf:
            stage_paths.add(f"tasks/todo/{uf[1].name}")
    git(root, "add", "-A", "--", *sorted(p for p in stage_paths if (root / p).exists() or p.startswith("tasks/")))
    git(root, "commit", "-m", f"task({task_id})[ops]: close {task_id} -> {new_state} ({review_val})")

    git(root, "branch", "-d", branch_name)
    trt.reset_task_runs(task_id, ledger_dir=root / ".supervisor" / "ledger")
    print(f"[OK] Accepted & merged {task_id} -> {done_rel} ({new_state}/{review_val}){unblock_note}; deleted '{branch_name}'.")
    return 0


def cmd_requeue(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    base = hc.resolve_default_base_branch(root, args.base_branch)
    task_id = require_root_task_id(args.task_id.strip(), "requeue")
    branch_name = f"task/{task_id}"

    if current_branch(root) != base:
        raise RuntimeError(f"requeue must run on '{base}' (currently on '{current_branch(root)}').")
    _cleanup_stale_task_temps(root, task_id)
    dirty = status_porcelain(root)
    if dirty:
        _assert_transition_recovery_changes(root, task_id)

    # Accepted tasks are terminal. In particular, do not let a retry after an
    # interrupted accept (done record committed, branch deletion pending)
    # silently downgrade DONE back to READY.
    found = find_task_file(root, task_id, queues=("active", "todo"))
    if not found:
        raise RuntimeError(f"Task {task_id} not found in task queues.")
    old_queue, task_path = found
    fname = task_path.name
    old_rel = f"tasks/{old_queue}/{fname}"
    todo_rel = f"tasks/todo/{fname}"

    _recover_interrupted_subtask_moves(root, task_id)
    family = task_family_files(root, task_id)
    branch_exists = git(root, "rev-parse", "--verify", "--quiet", branch_name, check=False).returncode == 0
    branch_children = _branch_child_records(root, branch_name, task_id) if branch_exists else {}
    for child_id, (child_fname, child_text) in branch_children.items():
        child_header, _child_body = split_header_body(child_text)
        child_state = parse_header_field(child_header, TASK_STATE_HEADER_RE)
        child_parent = parse_header_field(child_header, PARENT_HEADER_RE)
        if child_id in family:
            if family[child_id][4] != child_parent or _task_creation_key(family[child_id][2]) != _task_creation_key(child_text):
                raise RuntimeError(f"SUBTASK_RECORD_CONFLICT: {child_id} differs between master and {branch_name}.")
        else:
            family[child_id] = (
                "todo",
                root / "tasks" / "todo" / child_fname,
                child_text,
                child_state,
                child_parent,
            )
    children = _validate_family_tree(family, task_id)
    sources: dict[str, tuple[str, str, str | None]] = {
        child_id: (record[1].name, record[2], record[0] if record[1].is_file() else None)
        for child_id, record in family.items()
        if is_child_task_id(child_id)
    }
    for child_id, (child_fname, child_text) in branch_children.items():
        sources.setdefault(child_id, (child_fname, child_text, None))

    already_requeued = (
        old_queue == "todo"
        and family[task_id][3] == "READY"
        and all(
            family[child][0] == "todo" and family[child][3] == "READY" and family[child][1].is_file()
            for child in family if is_child_task_id(child)
        )
        and not dirty
    )
    if not already_requeued:
        # Move the root first. If the session stops, the READY intent is durable
        # in the worktree and a retry can finish the same family transition.
        if old_queue != "todo":
            atomic_move_task(task_path, root / todo_rel)
        todo_path = root / todo_rel
        root_text = todo_path.read_text(encoding="utf-8")
        header, body = split_header_body(root_text)
        new_header = set_header_line(header, "state", "READY")
        new_header = set_header_line(new_header, "review", "NOT_REQUESTED")
        new_header = set_header_line(new_header, "blocker", None)
        new_header = set_header_line(new_header, "branch", None)
        if args.allow_test_edit:
            new_header = append_allowed_test_edits(new_header, args.allow_test_edit)
        if args.note:
            new_header = set_header_line(new_header, "reviewer_note", args.note.strip())
        body_clean = re.sub(r"\n## Block Metrics\b.*\Z", "", body, flags=re.DOTALL)
        atomic_write_text(todo_path, new_header + body_clean.rstrip() + "\n")

        for child_id in _descendant_task_ids(children, task_id):
            if child_id not in sources:
                continue
            child_fname, child_text, current_queue = sources[child_id]
            source_path = family[child_id][1] if child_id in family and family[child_id][1].is_file() else None
            todo_child_path = root / "tasks" / "todo" / child_fname
            if source_path is not None and source_path != todo_child_path:
                atomic_move_task(source_path, todo_child_path)
            child_header, child_body = split_header_body(child_text if source_path is None else todo_child_path.read_text(encoding="utf-8"))
            child_header = set_header_line(child_header, "state", "READY")
            child_header = set_header_line(child_header, "review", "NOT_REQUESTED")
            child_header = set_header_line(child_header, "branch", None)
            child_header = set_header_line(child_header, "blocker", None)
            atomic_write_text(todo_child_path, child_header + child_body)

        update_root_md(
            root,
            task_id,
            old_queue="active",
            new_queue="todo",
            filename=fname,
            state_label="**`READY`**",
        )
        update_kanban_row(
            root,
            task_id,
            new_state="READY",
            new_review=None,
            new_rel_path=todo_rel,
        )
        update_status_md(
            root,
            old_rel=old_rel,
            new_rel=todo_rel,
            status_line=f"READY — requeued `{task_id}` for execution",
            current_task_line="none",
        )

        stage_paths = _task_queue_pathspecs(
            root,
            {fname, *(family[child_id][1].name for child_id in family if is_child_task_id(child_id))},
        )
        stage_paths.update({"tasks/ROOT.md", "ops/KANBAN.md", "ops/STATUS.md"})
        git(root, "add", "-A", "--", *sorted(p for p in stage_paths if (root / p).exists() or p.startswith("tasks/")))
        allow_note = f" (allowed_test_edits+={','.join(args.allow_test_edit)})" if args.allow_test_edit else ""
        git(root, "commit", "-m", f"task({task_id})[ops]: requeue {task_id} -> READY{allow_note}")

    allow_note = f" (allowed_test_edits+={','.join(args.allow_test_edit)})" if args.allow_test_edit else ""

    branch_note = ""
    if git(root, "rev-parse", "--verify", "--quiet", branch_name, check=False).returncode == 0:
        if args.drop_branch:
            git(root, "branch", "-D", branch_name)
            branch_note = f"; dropped '{branch_name}'"
        else:
            ts = datetime.now().strftime("%Y%m%d%H%M%S")
            archive_name = f"archive/task-{task_id}-{ts}"
            suffix = 1
            while git(root, "rev-parse", "--verify", "--quiet", archive_name, check=False).returncode == 0:
                archive_name = f"archive/task-{task_id}-{ts}-{suffix}"
                suffix += 1
            git(root, "branch", "-m", branch_name, archive_name)
            branch_note = f"; archived '{branch_name}' -> '{archive_name}'"
    ledger_dir = Path(args.ledger_dir) if getattr(args, "ledger_dir", "") else (root / ".supervisor" / "ledger")
    trt.reset_task_runs(task_id, ledger_dir=ledger_dir)
    print(f"[OK] Requeued {task_id} -> {todo_rel} (READY){allow_note}{branch_note}.")
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    root = args.repo_root.resolve()
    ledger_dir = Path(args.ledger_dir) if args.ledger_dir else (root / ".supervisor" / "ledger")
    records = trt.load_blocked_task_metrics(ledger_dir=ledger_dir)
    summary = trt.summarize_planning_insights(records)

    if args.json:
        print(json.dumps({"summary": summary, "records": records}, indent=2, ensure_ascii=False))
        return 0

    if not records:
        print(f"No blocked-task metrics recorded yet ({trt.blocked_metrics_path(ledger_dir)}).")
        return 0

    print(
        f"Blocked-Task Planning Metrics: {summary['count']} block event(s) across "
        f"{summary['distinct_tasks']} distinct task(s)"
    )
    print(f"  Triggers:        {summary['by_trigger']}")
    print(f"  Failure classes: {summary['by_failure_class']}")
    print("")
    print("| Task | Type | Trigger | Runs | Compactions | Children | Done | Repairs | Depth | Est. LOC | Scope | WIP Files | WIP LOC | Max File | Failures | Failure Class |")
    print("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for rec in records:
        est = rec.get("estimated_total_lines")
        est_s = str(est) if est is not None else "n/a"
        print(
            f"| {rec.get('task_id', '?')} | {rec.get('task_type', '?')} | {rec.get('trigger', '?')} | "
            f"{rec.get('unfinished_runs', 0)} | {rec.get('compaction_count', 0)} | "
            f"{rec.get('subtask_count', 0)} | {rec.get('subtask_completed_count', 0)} | "
            f"{rec.get('subtask_repair_count', 0)} | {rec.get('subtask_max_depth', 0)} | {est_s} | "
            f"{rec.get('scope_item_count', 0)} | {rec.get('wip_src_files', 0)} | "
            f"{rec.get('wip_total_lines', 0)} | {rec.get('wip_max_file_lines', 0)} | {rec.get('failure_count', 0)} | "
            f"{rec.get('dominant_failure_class', 'unknown')} |"
        )
    print("")
    print("Aggregated Profile:")
    for key, agg in summary["stats"].items():
        if agg is not None:
            print(f"  - {key}: median={agg['median']} (min={agg['min']}, max={agg['max']}, n={agg['n']})")
    if summary["recommendations"]:
        print("")
        print("Suggested Planning Caps for Qwen (data-driven from blocked tasks):")
        for rec_line in summary["recommendations"]:
            print(f"  - {rec_line}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Deterministic task lifecycle & feature-branch CLI.")
    parser.add_argument("--repo-root", type=Path, default=DEFAULT_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--base-branch", default="", help="Base integration branch (default: active integration branch / master).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show branch and task queue status.")
    p_status.set_defaults(func=cmd_status)

    p_subtask_create = sub.add_parser("subtask-create", help="Create one READY child task on the current root feature branch.")
    p_subtask_create.add_argument("parent_id", help="Current root or in-progress child task ID.")
    p_subtask_create.add_argument("--type", dest="task_type", choices=("bugfix", "feature", "improvement", "research"), required=True)
    p_subtask_create.add_argument("--title", required=True)
    p_subtask_create.add_argument("--objective", required=True)
    p_subtask_create.add_argument("--artifact", action="append", required=True, help="Concrete repository-relative file#symbol or file#block reference; repeatable.")
    p_subtask_create.add_argument("--scope", action="append", required=True, help="Scope item paired with each --artifact; repeatable.")
    p_subtask_create.add_argument("--acceptance", action="append", required=True, help="Concrete acceptance criterion; repeatable.")
    p_subtask_create.add_argument("--estimated-total-lines", type=int, required=True)
    p_subtask_create.add_argument("--subtask-kind", choices=("planned", "repair", "split"), default="planned")
    p_subtask_create.set_defaults(func=cmd_subtask_create)

    p_subtask_plan = sub.add_parser("subtask-plan", help="Reconcile a first unfinished run or verification-failure streak into one READY planning child.")
    p_subtask_plan.add_argument(
        "--trigger",
        choices=("unfinished_run", "verify_failures"),
        default="unfinished_run",
        help=argparse.SUPPRESS,
    )
    p_subtask_plan.add_argument("--trigger-key", default="", help=argparse.SUPPRESS)
    p_subtask_plan.add_argument("--reason", default="", help=argparse.SUPPRESS)
    p_subtask_plan.set_defaults(func=cmd_subtask_plan)

    p_subtask_create_batch = sub.add_parser("subtask-create-batch", help="Validate and atomically recover a structured batch of work children.")
    batch_input = p_subtask_create_batch.add_mutually_exclusive_group(required=True)
    batch_input.add_argument("--plan-file", default="", help="Path to a repo-relative JSON plan file (recommended: .qwen/subtask-plan.json; max 24 KiB).")
    batch_input.add_argument("--plan-json", default="", help="Compact JSON plan (max 24 KiB).")
    batch_input.add_argument("--plan-base64", default="", help="URL-safe base64 JSON plan (max 24 KiB).")
    p_subtask_create_batch.set_defaults(func=cmd_subtask_create_batch)

    p_subtask_next = sub.add_parser("subtask-next", help="Resume or load one child task from the current root branch.")
    p_subtask_next.set_defaults(func=cmd_subtask_next)

    p_subtask_done = sub.add_parser("subtask-done", help="Mark one active child task SUBTASK_DONE.")
    p_subtask_done.add_argument("task_id", help="Child task ID in the current root family.")
    p_subtask_done.add_argument("--summary", default="", help="Planning-child no-split outcome: NO_SPLIT_REQUIRED: <reason>.")
    p_subtask_done.set_defaults(func=cmd_subtask_done)

    p_claim = sub.add_parser("claim", help="Atomically claim READY task on master and create task/<id>.")
    p_claim.add_argument("task_id", help="14-digit task ID (YYYYMMDDHHMMSS).")
    p_claim.set_defaults(func=cmd_claim)

    p_block = sub.add_parser("block", help="Commit BLOCKED WIP escalation on task/<id> and return to master.")
    p_block.add_argument("task_id", help="14-digit task ID.")
    p_block.add_argument("--blocker", required=True, help="Blocker reason (e.g. 'FROZEN_TEST_CONFLICT ...').")
    p_block.add_argument("--test-changes", default="", help="Optional rationale for authorized test edits in WIP.")
    p_block.add_argument("--trigger", default="manual_block", help=argparse.SUPPRESS)
    p_block.add_argument("--ledger-dir", default="", help=argparse.SUPPRESS)
    p_block.add_argument("--stay", action="store_true", help="Stay on task/<id> instead of returning to master.")
    p_block.set_defaults(func=cmd_block)

    p_submit = sub.add_parser("submit", help="Verify, record Completion Record, create typed commits, return to master.")
    p_submit.add_argument("task_id", help="14-digit task ID.")
    p_submit.add_argument("--summary", required=True, help="Short English commit/completion summary.")
    p_submit.add_argument("--sources", required=True, help="Sources actually read/applied (KB IDs, files, URLs, or none).")
    p_submit.add_argument(
        "--traceability",
        required=True,
        help="Semicolon-separated requirement mapping: 'Scope#1 :: ProdFile.method :: TestFile.method (asserts X); ...'.",
    )
    p_submit.add_argument("--test-changes", default="", help="Rationale for any pre-authorized frozen test edits.")
    p_submit.add_argument("--limitations", default="none", help="Known limitations or 'none'.")
    p_submit.add_argument("--ledger-dir", default="", help=argparse.SUPPRESS)
    p_submit.add_argument("--skip-verify", action="store_true", help=argparse.SUPPRESS)
    p_submit.add_argument("--stay", action="store_true", help="Stay on task/<id> instead of returning to master.")
    p_submit.set_defaults(func=cmd_submit)

    p_accept = sub.add_parser("accept", help="Reviewer: merge task/<id> into master, move active->done, refresh dashboards.")
    p_accept.add_argument("task_id", help="14-digit task ID.")
    p_accept.add_argument(
        "--review",
        choices=("ACCEPTED", "LOCAL_REVIEWED"),
        default="ACCEPTED",
        help="Review verdict (ACCEPTED -> DONE; LOCAL_REVIEWED -> PENDING_CHANGE).",
    )
    p_accept.set_defaults(func=cmd_accept)

    p_requeue = sub.add_parser("requeue", help="Reviewer: move task back to todo/READY and optionally authorize test edits.")
    p_requeue.add_argument("task_id", help="14-digit task ID.")
    p_requeue.add_argument(
        "--allow-test-edit",
        action="append",
        default=[],
        help="Committed test file path to pre-authorize in HEAD (repeatable).",
    )
    p_requeue.add_argument("--note", default="", help="Optional reviewer note stored in task header.")
    p_requeue.add_argument("--ledger-dir", default="", help=argparse.SUPPRESS)
    p_requeue.add_argument("--drop-branch", action="store_true", help="Delete existing task/<id> branch.")
    p_requeue.set_defaults(func=cmd_requeue)

    p_metrics = sub.add_parser("metrics", help="Reviewer: show blocked-task planning metrics and recommended sizing caps.")
    p_metrics.add_argument("--json", action="store_true", help="Output raw JSON summary and records.")
    p_metrics.add_argument("--ledger-dir", default="", help=argparse.SUPPRESS)
    p_metrics.set_defaults(func=cmd_metrics)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"[task-cli ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
