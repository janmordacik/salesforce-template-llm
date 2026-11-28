#!/usr/bin/env python3
"""Deterministic workbench validator: links, skill frontmatter, and task states."""

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent

VALID_STATES = {
    "todo": {"PARENT", "READY", "BLOCKED", "BLOCKED_DECOMPOSITION"},
    "active": {"IN_PROGRESS", "BLOCKED", "BLOCKED_DECOMPOSITION"},
    "done": {"PENDING_CHANGE", "DONE"},
}
VALID_REVIEWS = {
    "NOT_REQUESTED",
    "PENDING_USER_REQUEST",
    "LOCAL_REVIEWED",
    "FIX_REQUIRED",
    "ACCEPTED",
}

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")
STATE_RE = re.compile(r"^- state:\s*(\S+)", re.MULTILINE)
REVIEW_RE = re.compile(r"^- review:\s*(\S+)", re.MULTILINE)


def collect_markdown_files() -> list[Path]:
    files: list[Path] = []
    for name in ("WORKBENCH.md", "STATUS.md", "KANBAN.md"):
        p = ROOT / name
        if p.exists():
            files.append(p)
    for folder in ("docs", "knowledge", "tasks", "salesforce-skills-qwencode"):
        base = ROOT / folder
        if base.exists():
            files.extend(sorted(base.rglob("*.md")))
    return files


def check_links(md_files: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in md_files:
        text = path.read_text(encoding="utf-8")
        # Strip fenced code blocks before checking links
        text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        for match in LINK_RE.finditer(text):
            href = match.group(1).strip()
            if not href or re.match(r"^(https?://|mailto:|file://)", href):
                continue
            target = (path.parent / href).resolve()
            if not target.exists():
                rel = path.relative_to(ROOT).as_posix()
                errors.append(f"BROKEN_LINK {rel} -> {href}")
    return errors


def check_skills() -> list[str]:
    errors: list[str] = []
    skills_dir = ROOT / "salesforce-skills-qwencode"
    for skill in sorted(skills_dir.rglob("SKILL.md")):
        folder = skill.parent.name
        text = skill.read_text(encoding="utf-8")
        pattern = rf"^---\r?\nname:\s*{re.escape(folder)}\r?\ndescription:\s*\S.+?\r?\n---"
        if not re.search(pattern, text, flags=re.DOTALL):
            rel = skill.relative_to(ROOT).as_posix()
            errors.append(f"INVALID_SKILL_FRONTMATTER {rel} (expected name: {folder})")
    return errors


def check_tasks() -> list[str]:
    errors: list[str] = []
    for queue, allowed in VALID_STATES.items():
        qdir = ROOT / "tasks" / queue
        if not qdir.exists():
            continue
        for task in sorted(qdir.glob("*.md")):
            text = task.read_text(encoding="utf-8")
            rel = task.relative_to(ROOT).as_posix()
            st = STATE_RE.search(text)
            rv = REVIEW_RE.search(text)
            if not st or st.group(1) not in allowed:
                got = st.group(1) if st else "MISSING"
                errors.append(f"INVALID_TASK_STATE {rel}: {got} (allowed in {queue}: {sorted(allowed)})")
            if not rv or rv.group(1) not in VALID_REVIEWS:
                got = rv.group(1) if rv else "MISSING"
                errors.append(f"INVALID_REVIEW_STATE {rel}: {got}")
            if st and st.group(1) == "PENDING_CHANGE" and "sources_used:" not in text:
                errors.append(f"MISSING_SOURCES_USED {rel}: PENDING_CHANGE task must record sources_used")
    return errors


def main() -> int:
    md_files = collect_markdown_files()
    errors = check_links(md_files) + check_skills() + check_tasks()
    if errors:
        for err in errors:
            print(err)
        return 1
    print(f"OK: validated {len(md_files)} markdown files, skills, and task states.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
