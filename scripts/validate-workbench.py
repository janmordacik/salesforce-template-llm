#!/usr/bin/env python3
"""Deterministic workbench validator: links, skill frontmatter, and task states."""

import argparse
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent

VALID_STATES = {
    "todo": {"PARENT", "READY", "BLOCKED", "BLOCKED_DECOMPOSITION"},
    "active": {"IN_PROGRESS", "SUBTASK_DONE", "BLOCKED", "BLOCKED_DECOMPOSITION"},
    "done": {"PENDING_CHANGE", "DONE"},
}
# On task/* feature branches, `task-cli.py claim` already moved the task to
# tasks/active/ on master, and `task-cli.py submit` sets PENDING_CHANGE in
# tasks/active/ until reviewer `accept` moves it to tasks/done/ on master.
TASK_BRANCH_ACTIVE_STATES = VALID_STATES["active"] | {"PENDING_CHANGE"}
VALID_REVIEWS = {
    "NOT_REQUESTED",
    "ASYNC_REVIEW_DO_NOT_STOP",
    "LOCAL_REVIEWED",
    "FIX_REQUIRED",
    "ACCEPTED",
}
VALID_TYPES = {"bugfix", "feature", "improvement", "research"}

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")
STATE_RE = re.compile(r"^- state:\s*(\S+)", re.MULTILINE)
REVIEW_RE = re.compile(r"^- review:\s*(\S+)", re.MULTILINE)
TYPE_RE = re.compile(r"^- type:\s*(.+?)\s*$", re.MULTILINE)
TASK_QUEUE_LINK_RE = re.compile(r"(?:^|/)tasks/(todo|active|done)/([^/]+\.md)$")
TASK_FILENAME_ID_RE = re.compile(r"^(\d{14})(?:-(\d{2}))?-(?:bugfix|feature|improvement|research)-")
PARENT_FIELD_RE = re.compile(r"^- parent:\s*(\S+)\s*$", re.MULTILINE)


def current_git_branch(root: Path = ROOT) -> str:
    try:
        proc = subprocess.run(
            ["git", "symbolic-ref", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except OSError:
        return ""


def _is_historical_doc(rel_posix: str) -> bool:
    """Immutable historical reports/records shouldn't be edited when linked tasks move queues."""
    return (
        rel_posix.startswith("docs/milestone-review-")
        or rel_posix.startswith("tasks/done/")
        or rel_posix == "ops/JOURNAL.md"
    )


def _task_exists_in_any_queue(target: Path, root: Path = ROOT) -> bool:
    """Return True if a missing tasks/<queue>/<name>.md exists in another queue."""
    try:
        rel = target.relative_to(root.resolve()).as_posix()
    except ValueError:
        return False
    m = TASK_QUEUE_LINK_RE.search(rel)
    if not m:
        return False
    fname = m.group(2)
    return any((root / "tasks" / q / fname).exists() for q in ("todo", "active", "done"))


def collect_markdown_files(root: Path = ROOT) -> list[Path]:
    files: list[Path] = []
    for folder in ("worker", "ops", "docs", "knowledge", "tasks"):
        base = root / folder
        if base.exists():
            files.extend(sorted(base.rglob("*.md")))
    return files


def check_links(md_files: list[Path], *, root: Path = ROOT, is_task_branch: bool = False) -> list[str]:
    errors: list[str] = []
    for path in md_files:
        text = path.read_text(encoding="utf-8")
        # Strip fenced code blocks before checking links
        text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        rel = path.relative_to(root).as_posix()
        historical = _is_historical_doc(rel)
        for match in LINK_RE.finditer(text):
            href = match.group(1).strip()
            if not href or re.match(r"^(https?://|mailto:|file://)", href):
                continue
            target = (path.parent / href).resolve()
            if not target.exists():
                if (is_task_branch or historical) and _task_exists_in_any_queue(target, root=root):
                    continue
                errors.append(f"BROKEN_LINK {rel} -> {href}")
    return errors


def check_skills(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    skills_dir = root / "worker" / "skills"
    if not skills_dir.exists():
        return errors
    for skill in sorted(skills_dir.rglob("SKILL.md")):
        folder = skill.parent.name
        text = skill.read_text(encoding="utf-8")
        pattern = rf"^---\r?\nname:\s*{re.escape(folder)}\r?\ndescription:\s*\S.+?\r?\n---"
        if not re.search(pattern, text, flags=re.DOTALL):
            rel = skill.relative_to(root).as_posix()
            errors.append(f"INVALID_SKILL_FRONTMATTER {rel} (expected name: {folder})")
    return errors


def check_tasks(*, root: Path = ROOT, is_task_branch: bool = False) -> list[str]:
    errors: list[str] = []
    task_records: dict[str, tuple[str, str, str, str]] = {}
    states_by_queue = dict(VALID_STATES)
    if is_task_branch:
        states_by_queue["active"] = TASK_BRANCH_ACTIVE_STATES

    for queue, allowed in states_by_queue.items():
        qdir = root / "tasks" / queue
        if not qdir.exists():
            continue
        for task in sorted(qdir.glob("*.md")):
            text = task.read_text(encoding="utf-8")
            rel = task.relative_to(root).as_posix()
            header = re.split(r"^##\s", text, maxsplit=1, flags=re.MULTILINE)[0]
            states = STATE_RE.findall(header)
            reviews = REVIEW_RE.findall(header)
            types = TYPE_RE.findall(header)
            if len(states) > 1:
                errors.append(f"DUPLICATE_TASK_STATE {rel}: {states}")
            if len(reviews) > 1:
                errors.append(f"DUPLICATE_REVIEW_STATE {rel}: {reviews}")
            if len(types) > 1:
                errors.append(f"DUPLICATE_TASK_TYPE {rel}: {types}")
            st = STATE_RE.search(header)
            rv = REVIEW_RE.search(header)
            tp = TYPE_RE.search(header)
            id_match = TASK_FILENAME_ID_RE.match(task.name)
            if id_match:
                root_id = id_match.group(1)
                task_id = f"{root_id}-{id_match.group(2)}" if id_match.group(2) else root_id
                parent_match = PARENT_FIELD_RE.search(header)
                parent_id = parent_match.group(1) if parent_match else ""
                if task_id in task_records:
                    errors.append(f"DUPLICATE_TASK_ID {task_id}: appears in multiple queues")
                task_records[task_id] = (queue, st.group(1) if st else "", parent_id, rel)
                if id_match.group(2) and st and st.group(1) not in {"READY", "IN_PROGRESS", "SUBTASK_DONE", "PENDING_CHANGE", "DONE"}:
                    errors.append(f"INVALID_SUBTASK_STATE {rel}: {st.group(1)}")
                if id_match.group(2):
                    child_state = st.group(1) if st else ""
                    expected_queue = {
                        "READY": "todo",
                        "IN_PROGRESS": "active",
                        "SUBTASK_DONE": "active",
                        "PENDING_CHANGE": "active" if is_task_branch else "done",
                        "DONE": "done",
                    }.get(child_state)
                    if expected_queue and queue != expected_queue:
                        errors.append(f"SUBTASK_QUEUE_STATE_MISMATCH {rel}: {child_state} belongs in tasks/{expected_queue}/")
            elif st and st.group(1) == "SUBTASK_DONE":
                errors.append(f"ROOT_TASK_CANNOT_BE_SUBTASK_DONE {rel}: SUBTASK_DONE is reserved for child tasks")
            if not st or st.group(1) not in allowed:
                got = st.group(1) if st else "MISSING"
                errors.append(f"INVALID_TASK_STATE {rel}: {got} (allowed in {queue}: {sorted(allowed)})")
            if not rv or rv.group(1) not in VALID_REVIEWS:
                got = rv.group(1) if rv else "MISSING"
                errors.append(f"INVALID_REVIEW_STATE {rel}: {got}")
            if not tp or tp.group(1) not in VALID_TYPES:
                got = tp.group(1) if tp else "MISSING"
                errors.append(f"INVALID_TASK_TYPE {rel}: {got} (allowed: {sorted(VALID_TYPES)})")
            if st and st.group(1) == "PENDING_CHANGE" and "sources_used:" not in text:
                errors.append(f"MISSING_SOURCES_USED {rel}: PENDING_CHANGE task must record sources_used")
            if st and st.group(1) == "DONE" and rv and rv.group(1) != "ACCEPTED":
                errors.append(
                    f"INVALID_DONE_REVIEW {rel}: state=DONE requires review=ACCEPTED (got {rv.group(1)}); "
                    "local workers must use state=PENDING_CHANGE + review=ASYNC_REVIEW_DO_NOT_STOP"
                )

    children_by_parent: dict[str, list[str]] = {}
    for task_id, (_queue, _state, parent_id, rel) in task_records.items():
        child_match = re.fullmatch(r"(\d{14})-(\d{2})", task_id)
        if not child_match:
            continue
        if not re.fullmatch(r"\d{14}(?:-\d{2})?", parent_id):
            errors.append(f"INVALID_SUBTASK_PARENT {rel}: child task requires a compact parent task ID")
            continue
        family_root = child_match.group(1)
        parent_root_match = re.match(r"^(\d{14})", parent_id)
        if not parent_root_match or parent_root_match.group(1) != family_root:
            errors.append(f"CROSS_FAMILY_SUBTASK_PARENT {rel}: parent {parent_id} is outside family {family_root}")
            continue
        if parent_id not in task_records:
            errors.append(f"MISSING_SUBTASK_PARENT {rel}: {parent_id}")
            continue
        children_by_parent.setdefault(parent_id, []).append(task_id)

    family_counts: dict[str, int] = {}
    for task_id, (_queue, _state, _parent, rel) in task_records.items():
        child_match = re.fullmatch(r"(\d{14})-\d{2}", task_id)
        root_id = child_match.group(1) if child_match else task_id
        family_counts[root_id] = family_counts.get(root_id, 0) + 1
    for root_id, count in family_counts.items():
        if count > 20:
            errors.append(f"MAX_SUBTASK_COUNT_ERROR {root_id}: {count} task records exceed the family limit 20")

    for task_id in children_by_parent:
        seen: set[str] = set()
        current = task_id
        while re.fullmatch(r"\d{14}-\d{2}", current):
            if current in seen:
                errors.append(f"SUBTASK_PARENT_CYCLE {task_id}: cycle detected")
                break
            seen.add(current)
            parent_id = task_records[current][2]
            if parent_id not in task_records:
                break
            current = parent_id

    terminal_child_states = {"SUBTASK_DONE", "PENDING_CHANGE", "DONE"}
    for parent_id, child_ids in children_by_parent.items():
        parent_state = task_records[parent_id][1]
        if parent_state in terminal_child_states:
            open_children = [child for child in child_ids if task_records[child][1] not in terminal_child_states]
            if open_children:
                errors.append(
                    f"SUBTASK_TERMINAL_PARENT_HAS_OPEN_CHILDREN {parent_id}: {', '.join(open_children)}"
                )
        if is_task_branch:
            for child_id in child_ids:
                child_state = task_records[child_id][1]
                if child_state == "READY" and parent_state not in {"IN_PROGRESS", "BLOCKED"}:
                    errors.append(
                        f"SUBTASK_PARENT_NOT_IN_PROGRESS {child_id}: READY child requires an IN_PROGRESS or BLOCKED parent on task branch"
                    )
    for queue in ("todo", "done"):
        fdir = root / "tasks-frontier" / queue
        if not fdir.exists():
            continue
        for task in sorted(fdir.glob("*.md")):
            text = task.read_text(encoding="utf-8")
            rel = task.relative_to(root).as_posix()
            header = re.split(r"^##\s", text, maxsplit=1, flags=re.MULTILINE)[0]
            types = TYPE_RE.findall(header)
            if len(types) > 1:
                errors.append(f"DUPLICATE_TASK_TYPE {rel}: {types}")
            tp = TYPE_RE.search(header)
            if not tp or tp.group(1) not in VALID_TYPES:
                got = tp.group(1) if tp else "MISSING"
                errors.append(f"INVALID_TASK_TYPE {rel}: {got} (allowed: {sorted(VALID_TYPES)})")
    return errors


REQUIRED_IGNORES = ("/.qwen-home/", "/.qwen/", "/.supervisor/", "/.tool-out/", "/.sfdx/", "/.sf/", ".env")
SKIP_SYMLINK_DIRS = {".git", "node_modules"}


def check_security_hygiene(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    gitignore = root / ".gitignore"
    if not gitignore.exists():
        errors.append("MISSING_GITIGNORE: .gitignore is required")
    else:
        lines = {line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines()}
        for entry in REQUIRED_IGNORES:
            if entry not in lines:
                errors.append(f"MISSING_GITIGNORE_ENTRY .gitignore: missing {entry}")

    root_resolved = root.resolve()
    stack = [root]
    while stack:
        current = stack.pop()
        for child in current.iterdir():
            if child.name in SKIP_SYMLINK_DIRS:
                continue
            if child.is_symlink():
                try:
                    target = child.resolve()
                    target.relative_to(root_resolved)
                except ValueError:
                    rel = child.relative_to(root).as_posix()
                    errors.append(f"OUTSIDE_SYMLINK {rel} -> {child.resolve()}")
                continue
            if child.is_dir():
                stack.append(child)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate workbench links, skills, task states, and hygiene.")
    parser.add_argument("--branch", default="", help="Override git branch name (defaults to current HEAD branch).")
    args = parser.parse_args()

    branch = args.branch.strip() or current_git_branch(ROOT)
    is_task_branch = branch.startswith("task/")

    md_files = collect_markdown_files(ROOT)
    errors = (
        check_links(md_files, root=ROOT, is_task_branch=is_task_branch)
        + check_skills(ROOT)
        + check_tasks(root=ROOT, is_task_branch=is_task_branch)
        + check_security_hygiene(ROOT)
    )
    if errors:
        for err in errors:
            print(err)
        return 1
    mode = f" (task branch: {branch})" if is_task_branch else ""
    print(f"OK: validated {len(md_files)} markdown files, skills, task states, and security hygiene{mode}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
