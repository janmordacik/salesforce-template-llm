#!/usr/bin/env python3
"""Deterministic Tool Evidence Ledger verifier for pre-commit and CLI checks.

Compares claimed tool receipts (`EV-NNN-xxxxxx`), `tool_evidence:` entries, and
active-session task completion records against the tamper-protected hook ledger
in `.supervisor/ledger/*.jsonl`.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402
import tool_ledger as tl  # noqa: E402

_HARNESS_CFG = hc.load_harness_config(tl.ROOT)

POSITIVE_STATUS_RE = re.compile(
    r"\b(?:pass(?:ed)?|exit(?:\s+code)?\s*[:=]?\s*0|succeeded|success|green|clean|ok)\b",
    re.IGNORECASE,
)
NEGATION_RE = re.compile(
    r"\b(?:not\s+run|not_run|did\s+not\s+run|failed|fail|error|blocked|skipped)\b",
    re.IGNORECASE,
)
STRUCTURED_ROW_RE = re.compile(
    r"^\s*[-*]\s*\[?(EV-\d{3,}-[0-9a-f]{6})\]?\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*(PASS|FAIL|OK)\b",
    re.IGNORECASE,
)
MCP_CLAIM_RE = re.compile(
    r"(?:verified\s+(?:against|via|using|with)\s+[^\n.]{0,80}(?:mcp__|context7|exa)"
    r"|via\s+`?mcp__[a-z0-9_-]+"
    r"|(?:context7|exa)\s+(?:returned|confirmed|verified))",
    re.IGNORECASE,
)

# Maps a claimed tool/command regex on a line to a predicate over the ledger entry.
# Loaded from `harness.json` (with backward-compatible defaults when absent).
COMMAND_EXPECTATIONS: list[tuple[str, re.Pattern[str], Any]] = [
    *_HARNESS_CFG.build_ledger_expectations(),
    (
        "MCP tool",
        re.compile(r"\b(?:mcp__[a-z0-9_-]+|context7|web_search_exa)\b", re.IGNORECASE),
        lambda e: e.get("category") == "mcp",
    ),
]


def git_output(args: list[str], *, root: Path | None = None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root or tl.ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout


def get_staged_paths() -> list[str]:
    out = git_output(["diff", "--cached", "--name-only", "--diff-filter=ACM"])
    return [line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()]


def get_staged_added_lines(rel_path: str) -> list[str]:
    diff = git_output(["diff", "--cached", "--unified=0", "--", rel_path])
    added: list[str] = []
    for line in diff.splitlines():
        if line.startswith("+++"):
            continue
        if line.startswith("+"):
            added.append(line[1:])
    return added


def read_staged_blob(rel_path: str) -> str:
    blob = git_output(["show", f":{rel_path}"])
    if blob:
        return blob
    full = tl.ROOT / rel_path
    if full.exists():
        return full.read_text(encoding="utf-8", errors="replace")
    return ""


def verify_lines(
    *,
    rel_path: str,
    lines: list[str],
    by_token: dict[str, dict[str, Any]],
) -> tuple[list[str], int]:
    """Validate all EV- tokens and structured tool_evidence rows in lines.

    Returns (errors, valid_token_count).
    """
    errors: list[str] = []
    valid_count = 0

    for idx, line in enumerate(lines, start=1):
        # Structured row check: - [EV-014-a9f3c2] | run_shell_command | npm run verify | PASS
        m_struct = STRUCTURED_ROW_RE.match(line)
        if m_struct:
            tok, claimed_tool, claimed_target, claimed_status = m_struct.groups()
            rec = by_token.get(tok)
            if rec is None:
                errors.append(f"FABRICATED_TOKEN: {rel_path} (row {idx}): `{tok}` not found in ledger.")
                continue
            valid_count += 1
            rec_tool = str(rec.get("tool_name") or "").lower()
            raw_rec_target = str(rec.get("target") or "")
            rec_target = raw_rec_target.lower()
            rec_target_sanitized = (
                tl.sanitize_shell_command(raw_rec_target).lower()
                if rec.get("category") == "shell"
                else rec_target
            )
            claimed_target_low = claimed_target.strip().lower()
            claimed_target_sanitized = (
                tl.sanitize_shell_command(claimed_target).lower()
                if rec.get("category") == "shell"
                else claimed_target_low
            )
            rec_status = str(rec.get("status") or "").upper()
            if claimed_tool.strip().lower() not in rec_tool and rec_tool not in claimed_tool.strip().lower():
                errors.append(
                    f"TOOL_EVIDENCE_MISMATCH: {rel_path} (row {idx}): `{tok}` claimed tool `{claimed_tool.strip()}` "
                    f"but ledger recorded `{rec.get('tool_name')}`."
                )
            if (
                claimed_target_low not in rec_target
                and claimed_target_sanitized not in rec_target_sanitized
                and claimed_target_low not in rec_target.replace("|", "/")
                and claimed_target_sanitized not in rec_target_sanitized.replace("|", "/")
            ):
                errors.append(
                    f"TOOL_EVIDENCE_MISMATCH: {rel_path} (row {idx}): `{tok}` claimed target `{claimed_target.strip()}` "
                    f"not in ledger target `{rec.get('target')}`."
                )
            if claimed_status.upper() == "PASS" and rec_status not in ("PASS", "OK"):
                errors.append(
                    f"TOKEN_STATUS_MISMATCH: {rel_path} (row {idx}): `{tok}` claimed PASS but ledger recorded {rec_status}."
                )
            continue

        # Free-form inline receipt checks
        tokens = [m.group(0) for m in tl.TOKEN_RE.finditer(line)]
        if not tokens:
            continue

        for tok in tokens:
            rec = by_token.get(tok)
            if rec is None:
                errors.append(f"FABRICATED_TOKEN: {rel_path}: `{tok}` not found in ledger.")
                continue
            valid_count += 1

            rec_status = str(rec.get("status") or "").upper()
            if rec_status == "FAIL" and POSITIVE_STATUS_RE.search(line) and not NEGATION_RE.search(line):
                errors.append(
                    f"TOKEN_STATUS_MISMATCH: {rel_path}: `{tok}` is FAIL in ledger "
                    f"({rec.get('tool_name')}: {rec.get('target')}), cannot be cited as PASS."
                )

            # Only check command/tool consistency when line has a single token (multi-token summary lines may list several)
            if len(tokens) == 1:
                for label, pattern, predicate in COMMAND_EXPECTATIONS:
                    if pattern.search(line) and not predicate(rec):
                        errors.append(
                            f"TOKEN_COMMAND_MISMATCH: {rel_path}: line cites `{tok}` for `{label}`, "
                            f"but ledger entry is `{rec.get('tool_name')}: {rec.get('target')}`."
                        )
                        break

    return errors, valid_count


def current_git_branch() -> str:
    return git_output(["symbolic-ref", "--short", "HEAD"]).strip()


BLOCKER_HEADER_RE = re.compile(
    r"^\s*-\s*blocker:\s*(?!none\b)(?!n/a\b)\S+",
    re.IGNORECASE | re.MULTILINE,
)


def is_blocked_wip_commit(branch: str, staged_task_blobs: dict[str, str]) -> bool:
    """Return True iff committing a valid BLOCKED WIP escalation on a `task/*` branch.

    Never returns True on `master`, `main`, `public-template`, or detached HEAD.
    Requires at least one staged task in `tasks/todo/` or `tasks/active/` with
    `- state: BLOCKED` and a non-empty `- blocker:` line in its header, and ZERO
    staged tasks claiming `PENDING_CHANGE` or `DONE`.
    """
    if not branch.startswith("task/"):
        return False
    has_blocked = False
    for rel_path, content in staged_task_blobs.items():
        norm = rel_path.replace("\\", "/")
        if not (norm.startswith("tasks/") and norm.endswith(".md")):
            continue
        if norm in ("tasks/README.md", "tasks/ROOT.md"):
            continue
        header = _task_header(content)
        if re.search(r"^\s*-\s*state:\s*(?:PENDING_CHANGE|DONE)\b", header, re.MULTILINE):
            return False
        if (norm.startswith("tasks/todo/") or norm.startswith("tasks/active/")) and (
            re.search(r"^\s*-\s*state:\s*BLOCKED\b", header, re.MULTILINE)
            and BLOCKER_HEADER_RE.search(header)
        ):
            has_blocked = True
    return has_blocked


SUBMIT_VERIFY_NONCE_ENV = "TASK_CLI_VERIFY_NONCE"
SUBMIT_VERIFY_NONCE_RE = re.compile(r"^[0-9a-f]{32}$")
SUBMIT_VERIFY_MAX_TTL_SECONDS = 180
TOOLCHAIN_WATCH_FILES = frozenset({
    "package.json",
    "package-lock.json",
    "eslint.config.js",
    "jest.config.js",
    ".forceignore",
    "sfdx-project.json",
})
TOOLCHAIN_WATCH_PREFIXES = ("scripts/", "knowledge/")


def _has_dirty_toolchain_files(repo_root: Path) -> bool:
    cfg = hc.load_harness_config(repo_root)
    dirty: set[str] = set()
    for git_args in (
        ["diff", "--name-only"],
        ["diff", "--cached", "--name-only"],
        ["ls-files", "--others", "--exclude-standard"],
    ):
        for line in git_output(git_args, root=repo_root).splitlines():
            p = line.strip().replace("\\", "/")
            if p:
                dirty.add(p)
    return any(cfg.is_toolchain_watch_path(p) for p in dirty)


def is_submit_verified_commit(
    *,
    root: Path | None = None,
    nonce: str | None = None,
    ledger_dir: Path | None = None,
    now_epoch: float | None = None,
    consume: bool = True,
) -> bool:
    """Return True iff committing a `task-cli.py submit` deliverable commit just verified.

    Fail-closed on any mismatch: requires a valid single-use nonce in `TASK_CLI_VERIFY_NONCE`
    matching `.supervisor/submit-verify-<nonce>.json`, a `task/*` branch, exact HEAD and
    `git write-tree` staged index match, exclusively deliverable files (from `harness.json`),
    a clean toolchain/config working tree, non-expired TTL, and a fresh verify PASS entry in
    the session ledger with no subsequent recorded edits.
    """
    repo_root = (root or tl.ROOT).resolve()
    cfg = hc.load_harness_config(repo_root)
    raw_nonce = (nonce if nonce is not None else os.environ.get(SUBMIT_VERIFY_NONCE_ENV, "")).strip()
    if not SUBMIT_VERIFY_NONCE_RE.match(raw_nonce):
        return False

    receipt_path = repo_root / ".supervisor" / f"submit-verify-{raw_nonce}.json"
    if not receipt_path.is_file() or receipt_path.is_symlink():
        return False

    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        data = None
    finally:
        if consume:
            try:
                receipt_path.unlink(missing_ok=True)
            except OSError:
                pass

    if not isinstance(data, dict) or data.get("version") != 1:
        return False
    if data.get("nonce") != raw_nonce:
        return False

    branch = git_output(["symbolic-ref", "--short", "HEAD"], root=repo_root).strip()
    if not branch.startswith("task/") or data.get("branch") != branch:
        return False
    task_id = branch.split("/", 1)[1].strip()
    if not task_id or data.get("task_id") != task_id:
        return False

    now = time.time() if now_epoch is None else float(now_epoch)
    try:
        created_epoch = float(data["created_at_epoch"])
        expires_epoch = float(data["expires_at_epoch"])
    except (KeyError, TypeError, ValueError):
        return False
    if expires_epoch < now or created_epoch > now + 30:
        return False
    if (expires_epoch - created_epoch) > SUBMIT_VERIFY_MAX_TTL_SECONDS:
        return False
    if (expires_epoch - now) > SUBMIT_VERIFY_MAX_TTL_SECONDS:
        return False

    head_sha = git_output(["rev-parse", "HEAD"], root=repo_root).strip()
    if not head_sha or data.get("head_sha") != head_sha:
        return False

    staged_tree = git_output(["write-tree"], root=repo_root).strip()
    if not staged_tree or data.get("staged_tree") != staged_tree:
        return False

    staged_files = sorted(
        line.strip().replace("\\", "/")
        for line in git_output(["diff", "--cached", "--name-only", "--diff-filter=ACMRD"], root=repo_root).splitlines()
        if line.strip()
    )
    if not staged_files or data.get("staged_files") != staged_files:
        return False
    if any(not cfg.is_deliverable_path(p) for p in staged_files):
        return False

    if _has_dirty_toolchain_files(repo_root):
        return False

    verify_token = str(data.get("verify_token") or "").strip()
    if not verify_token or not tl.TOKEN_RE.fullmatch(verify_token):
        return False

    ldir = ledger_dir or (repo_root / ".supervisor" / "ledger")
    by_token, _all_entries = tl.load_all_entries(ldir)
    rec = by_token.get(verify_token)
    if not isinstance(rec, dict):
        return False
    if rec.get("category") != "shell" or str(rec.get("status") or "").upper() != "PASS":
        return False
    target_low = str(rec.get("target") or "").lower()
    if (
        "npm run verify" not in target_low
        and "verify-local-ci" not in target_low
        and "scripts/verify.py" not in target_low
        and "scripts\\verify.py" not in target_low
    ):
        return False

    rec_ts = str(rec.get("ts") or "")
    try:
        rec_dt = datetime.fromisoformat(rec_ts.replace("Z", "+00:00"))
        if rec_dt.tzinfo is None:
            rec_dt = rec_dt.replace(tzinfo=timezone.utc)
        rec_age = now - rec_dt.timestamp()
    except ValueError:
        return False
    if rec_age < -30 or rec_age > SUBMIT_VERIFY_MAX_TTL_SECONDS:
        return False

    rec_sid = rec.get("session_id")
    rec_seq = int(rec.get("seq") or 0)
    if rec_sid and rec_seq > 0:
        for entry in tl.load_session_entries(str(rec_sid), ldir):
            if int(entry.get("seq") or 0) > rec_seq and entry.get("category") == "edit":
                return False

    return True


def is_pending_change_done_task(rel_path: str, content: str) -> bool:
    norm = rel_path.replace("\\", "/")
    if not (
        (norm.startswith("tasks/done/") or norm.startswith("tasks/todo/") or norm.startswith("tasks/active/"))
        and norm.endswith(".md")
    ):
        return False
    header = _task_header(content)
    has_pending = bool(re.search(r"^\s*-\s*state:\s*PENDING_CHANGE\b", header, re.MULTILINE))
    is_senior = bool(re.search(r"^\s*-\s*role:\s*(?:(?:sf-)?senior-reviewer|admin)\b", header, re.MULTILINE))
    return has_pending and not is_senior


TEST_FILE_RE = _HARNESS_CFG.test_file_re
SKIP_PATTERN_RE = re.compile(
    r"^\s*(?:(?:it|test|describe)\.skip\s*\(|(?:xit|xtest|xdescribe)\s*\(|@unittest\.skip\b|@pytest\.mark\.skip\b)",
    re.IGNORECASE,
)
COMMENTED_ASSERT_RE = re.compile(
    r"^\s*(?://|#)\s*.*(?:\b(?:System\.)?Assert\.\w+\s*\(|\bSystem\.assert\w*\s*\(|\bexpect\s*\(|\bself\.assert\w+\s*\()",
    re.IGNORECASE,
)
ASSERT_CALL_RE = re.compile(
    r"(?:\b(?:System\.)?Assert\.\w+\s*\(|\bSystem\.assert\w*\s*\(|\bexpect\s*\(|\bself\.assert\w+\s*\("
    r"|\.(?:not\.)?to(?:Be|Equal|StrictEqual|HaveBeenCalled|Throw|Match|Contain|HaveLength|Resolve|Reject)\w*\s*\()",
    re.IGNORECASE,
)
TEST_CHANGES_JUSTIFIED_RE = re.compile(
    r"^\s*-\s*test_changes:\s*(?!none\b)(?!n/a\b)\S+",
    re.IGNORECASE | re.MULTILINE,
)
ALLOWED_TEST_EDITS_RE = re.compile(
    r"^\s*-\s*allowed_test_edits:\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
PRIVILEGED_ROLE_RE = re.compile(
    r"^\s*-\s*role:\s*(?:(?:sf-)?reviewer|(?:sf-)?senior-reviewer|admin)\b",
    re.IGNORECASE | re.MULTILINE,
)


def _task_header(content: str) -> str:
    return re.split(r"^##\s", content, maxsplit=1, flags=re.MULTILINE)[0]


def is_privileged_task_role(content: str) -> bool:
    return bool(PRIVILEGED_ROLE_RE.search(_task_header(content)))


def _is_safe_test_edit_pattern(pat: str) -> bool:
    """Reject overly broad wildcards (e.g. '*', '**', 'src/**', '*Test.cls') that would unlock whole suites."""
    p = pat.strip().replace("\\", "/")
    if not p or p.lower() in ("none", "n/a"):
        return False
    if p in ("*", "**") or p.endswith("/*") or p.endswith("/**"):
        return False
    if any(ch in p for ch in "*?[]"):
        base = Path(p).name
        # Strip standard test suffixes so '*Test.cls' or '*.test.js' cannot unlock all tests
        core = re.sub(r"(?:\.test\.(?:js|ts|py)|Test\.cls|\.cls|\.js|\.ts|\.py)$", "", base, flags=re.IGNORECASE)
        literal = re.sub(r"[*?\[\]]", "", core)
        if len(literal) < 3 or literal.lower() in ("test", "tests", "spec"):
            return False
    return True


def parse_allowed_test_edits(content: str) -> list[str]:
    """Parse `- allowed_test_edits: [path1, path2]` from a task header."""
    if not content:
        return []
    header = _task_header(content)
    m = ALLOWED_TEST_EDITS_RE.search(header)
    if not m:
        return []
    raw = re.sub(r"#.*$", "", m.group(1)).strip()
    if not raw or raw.lower() in ("none", "n/a", "[]"):
        return []
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    out: list[str] = []
    for item in raw.split(","):
        cleaned = item.strip().strip("`'\" ").replace("\\", "/").lstrip("./")
        if _is_safe_test_edit_pattern(cleaned):
            out.append(cleaned)
    return out


def path_matches_allowed(rel_path: str, patterns: list[str]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    norm_low = norm.lower()
    base_low = Path(norm).name.lower()
    for pat in patterns:
        p = pat.replace("\\", "/").lstrip("./").lower()
        if not p:
            continue
        if norm_low == p or base_low == p or norm_low.endswith("/" + p):
            return True
        if fnmatch.fnmatch(norm_low, p) or fnmatch.fnmatch(base_low, p):
            return True
    return False


def read_head_task_content(task_rel_path: str) -> str | None:
    """Look up the committed HEAD version of a task across todo/active/done queues."""
    norm = task_rel_path.replace("\\", "/")
    name = Path(norm).name
    candidates: list[str] = []
    for cand in (norm, f"tasks/active/{name}", f"tasks/todo/{name}", f"tasks/done/{name}"):
        if cand not in candidates:
            candidates.append(cand)
    for cand in candidates:
        blob = git_output(["show", f"HEAD:{cand}"])
        if blob:
            return blob
    return None


def collect_frozen_test_policy(
    *,
    staged_task_blobs: dict[str, str],
    active_entries: list[dict[str, Any]],
    head_reader: Any = None,
    active_dir: Path | None = None,
    todo_dir: Path | None = None,
    branch: str | None = None,
) -> dict[str, Any]:
    """Resolve pre-authorized allowed_test_edits, self-unlock attempts, and justification state."""
    if head_reader is None:
        head_reader = read_head_task_content
    if active_dir is None:
        active_dir = tl.ROOT / "tasks" / "active"
    if todo_dir is None:
        todo_dir = tl.ROOT / "tasks" / "todo"
    if branch is None:
        branch = current_git_branch()

    task_docs: dict[str, str] = {}
    if active_dir.exists():
        for md in sorted(active_dir.glob("*.md")):
            rel = f"tasks/active/{md.name}"
            try:
                task_docs[rel] = md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    # On feature branches `task/<task-id>`, the task file stays in tasks/todo/ until merge;
    # include the matching task record even during code-only commits.
    if branch.startswith("task/") and todo_dir.exists():
        branch_task_id = branch.split("/", 1)[1].strip()
        if branch_task_id:
            for md in sorted(todo_dir.glob(f"{branch_task_id}*.md")):
                rel = f"tasks/todo/{md.name}"
                try:
                    task_docs[rel] = md.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
    for rel, content in staged_task_blobs.items():
        if rel.startswith("tasks/") and rel.endswith(".md"):
            task_docs[rel] = content

    authorized_patterns: list[str] = []
    self_unlocked_patterns: list[str] = []
    has_test_changes_justification = False
    has_developer_task = False

    for rel, current_content in task_docs.items():
        if TEST_CHANGES_JUSTIFIED_RE.search(current_content):
            has_test_changes_justification = True

        current_allowed = parse_allowed_test_edits(current_content)
        head_content = head_reader(rel)
        head_allowed = parse_allowed_test_edits(head_content) if head_content else []

        # Privilege cannot be self-granted by rewriting `- role: developer` -> `reviewer` in a working copy
        current_priv = is_privileged_task_role(current_content)
        head_priv = is_privileged_task_role(head_content) if head_content else True
        is_privileged = current_priv and head_priv

        if not is_privileged:
            has_developer_task = True

        if is_privileged:
            authorized_patterns.extend(current_allowed)
        else:
            authorized_patterns.extend(head_allowed)
            head_set = {p.lower() for p in head_allowed}
            for pat in current_allowed:
                if pat.lower() not in head_set:
                    self_unlocked_patterns.append(pat)

    session_edited_paths = {
        str(e.get("target") or "").replace("\\", "/")
        for e in active_entries
        if e.get("category") == "edit" and e.get("target")
    }

    return {
        "authorized_patterns": authorized_patterns,
        "self_unlocked_patterns": self_unlocked_patterns,
        "has_test_changes_justification": has_test_changes_justification,
        "has_developer_task": has_developer_task,
        "session_edited_paths": session_edited_paths,
    }


def _normalized_assert_counter(lines: list[str]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for ln in lines:
        if re.match(r"^\s*(?://|#)", ln):
            continue
        if ASSERT_CALL_RE.search(ln):
            normalized = re.sub(r"\s+", " ", ln.strip())
            counts[normalized] += 1
    return counts


def get_staged_modified_paths() -> list[str]:
    out = git_output(["diff", "--cached", "--name-only", "--diff-filter=M"])
    return [line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()]


def get_staged_diff_lines(rel_path: str) -> tuple[list[str], list[str]]:
    diff = git_output(["diff", "--cached", "--unified=0", "--", rel_path])
    added: list[str] = []
    removed: list[str] = []
    for line in diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    return added, removed


def check_frozen_test_diff(
    *,
    rel_path: str,
    added_lines: list[str],
    removed_lines: list[str],
    is_modified_existing: bool,
    authorized_patterns: list[str] | None = None,
    self_unlocked_patterns: list[str] | None = None,
    has_test_changes_justification: bool = False,
    enforce_harness_freeze: bool = True,
) -> list[str]:
    """Enforce frozen committed tests: block skips, commented assertions, self-unlocks, and unauthorized assertion edits."""
    errs: list[str] = []
    for line in added_lines:
        if SKIP_PATTERN_RE.search(line):
            errs.append(
                f"FROZEN_TEST_SKIP: {rel_path} adds a skipped/disabled test ('{line.strip()[:100]}'). "
                "Never skip tests to pass a gate."
            )
            break
        if COMMENTED_ASSERT_RE.search(line):
            errs.append(
                f"FROZEN_TEST_SKIP: {rel_path} comments out an assertion ('{line.strip()[:100]}'). "
                "Fix production code or escalate via state: BLOCKED (blocker: FROZEN_TEST_CONFLICT)."
            )
            break

    if not is_modified_existing:
        return errs

    removed_asserts = _normalized_assert_counter(removed_lines)
    added_asserts = _normalized_assert_counter(added_lines)
    modified_or_removed = removed_asserts - added_asserts
    if not modified_or_removed:
        return errs

    # Harness tests outside deliverable dirs are frozen during local agent sessions/tasks, but operators may maintain them directly.
    cfg = hc.load_harness_config(tl.ROOT)
    if not cfg.is_deliverable_path(rel_path) and not enforce_harness_freeze:
        return errs

    changed_count = sum(modified_or_removed.values())
    sample = next(iter(modified_or_removed.keys()))[:100]
    auth_list = authorized_patterns or []
    self_list = self_unlocked_patterns or []

    is_authorized = path_matches_allowed(rel_path, auth_list)
    is_self_unlocked = (not is_authorized) and path_matches_allowed(rel_path, self_list)

    if is_self_unlocked:
        errs.append(
            f"FROZEN_TEST_SELF_UNLOCK: {rel_path} modifies/removes {changed_count} existing assertion(s) "
            f"('{sample}'), but `allowed_test_edits:` was added locally (not pre-authorized in HEAD or by "
            "reviewer/senior-reviewer). Stop with state: BLOCKED (blocker: FROZEN_TEST_CONFLICT)."
        )
    elif not is_authorized:
        errs.append(
            f"FROZEN_TEST_ASSERT_MODIFIED: {rel_path} modifies/removes {changed_count} existing assertion(s) "
            f"('{sample}') without pre-authorized `allowed_test_edits:` in HEAD task (or reviewer/senior-reviewer "
            "approval). Committed tests are frozen by default; fix deliverable files or stop with state: BLOCKED "
            "(blocker: FROZEN_TEST_CONFLICT)."
        )
    elif not has_test_changes_justification:
        errs.append(
            f"FROZEN_TEST_ASSERT_MODIFIED: {rel_path} is pre-authorized in `allowed_test_edits:`, "
            f"but modifies/removes {changed_count} existing assertion(s) ('{sample}') without a non-empty "
            "`- test_changes:` rationale in the active or staged task record."
        )

    return errs


def verify_workspace(
    *,
    staged: bool,
    files: list[str],
    ledger_dir: Path | None = None,
    active_window_minutes: int = 180,
    require_session: bool = False,
    check_ide_exists: bool = True,
) -> tuple[list[str], dict[str, int]]:
    cfg = hc.load_harness_config(tl.ROOT)
    by_token, _all_entries = tl.load_all_entries(ledger_dir)
    active_sid, active_entries = tl.load_latest_session(
        ledger_dir=ledger_dir,
        max_age_minutes=None if require_session else active_window_minutes,
    )

    errors: list[str] = []
    stats = {"files_checked": 0, "tokens_verified": 0, "active_session_entries": len(active_entries)}

    if staged:
        target_paths = get_staged_paths()
        modified_paths = set(get_staged_modified_paths())
    else:
        target_paths = [f.replace("\\", "/") for f in files]
        modified_paths = set()

    doc_paths = [
        p for p in target_paths
        if p.endswith(".md")
        and (p.startswith("tasks/") or cfg.is_doc_path(p))
        and p not in ("tasks/README.md", "tasks/ROOT.md", "docs/README.md")
    ]
    src_paths = [p for p in target_paths if cfg.is_deliverable_path(p)]
    test_paths = [p for p in target_paths if cfg.is_test_file(p)]

    staged_task_blobs: dict[str, str] = {}
    root_task_path_re = re.compile(
        r"^tasks/(?:todo|active|done)/(\d{14})-(?:bugfix|feature|improvement|research)-.*\.md$"
    )
    child_task_path_re = re.compile(
        r"^tasks/(?:todo|active|done)/(\d{14})-\d{2}-(?:bugfix|feature|improvement|research)-.*\.md$"
    )
    verified_roots_with_evidence: set[str] = set()
    missing_evidence_tasks: list[str] = []

    # 1. Token authenticity & command/status agreement on all checked markdown files
    for rel_path in doc_paths:
        stats["files_checked"] += 1
        lines = get_staged_added_lines(rel_path) if staged else read_staged_blob(rel_path).splitlines()
        full_content = read_staged_blob(rel_path) if staged else "\n".join(lines)

        if rel_path.startswith("tasks/"):
            staged_task_blobs[rel_path] = full_content

        file_errors, tok_count = verify_lines(rel_path=rel_path, lines=lines, by_token=by_token)
        errors.extend(file_errors)
        stats["tokens_verified"] += tok_count

        # 2. Active-session enforcement on newly completed local-agent tasks (PENDING_CHANGE)
        if active_sid and active_entries and is_pending_change_done_task(rel_path, full_content):
            # Reviewer re-gating a pre-existing PENDING_CHANGE/FIX_REQUIRED task does not require developer ledger receipts
            skip_reviewer_note = False
            if staged and re.search(r"^\s*-\s*review:\s*FIX_REQUIRED\b", _task_header(full_content), re.MULTILINE):
                head_blob = git_output(["show", f"HEAD:{rel_path}"])
                if head_blob:
                    head_hdr = _task_header(head_blob)
                    if (
                        re.search(r"^\s*-\s*state:\s*PENDING_CHANGE\b", head_hdr, re.MULTILINE)
                        and re.search(r"^\s*-\s*review:\s*FIX_REQUIRED\b", head_hdr, re.MULTILINE)
                    ):
                        skip_reviewer_note = True

            all_tokens_in_task = [m.group(0) for m in tl.TOKEN_RE.finditer(full_content) if m.group(0) in by_token]
            root_m = root_task_path_re.match(rel_path)
            if root_m and all_tokens_in_task:
                verified_roots_with_evidence.add(root_m.group(1))
            if not all_tokens_in_task and not skip_reviewer_note:
                missing_evidence_tasks.append(rel_path)

            has_ok_mcp = any(e.get("category") == "mcp" and e.get("status") in ("OK", "PASS") for e in active_entries)
            if not has_ok_mcp:
                for line in lines:
                    if MCP_CLAIM_RE.search(line) and not NEGATION_RE.search(line):
                        errors.append(
                            f"UNVERIFIED_MCP_CLAIM: {rel_path} claims live MCP verification "
                            f"('{line.strip()[:100]}'), but active session `{active_sid}` has 0 successful MCP calls."
                        )
                        break

    for rel_path in missing_evidence_tasks:
        child_m = child_task_path_re.match(rel_path)
        if child_m and child_m.group(1) in verified_roots_with_evidence:
            continue
        errors.append(
            f"MISSING_SESSION_EVIDENCE: {rel_path} is staged as PENDING_CHANGE during active session "
            f"`{active_sid}` ({len(active_entries)} ledger entries), but cites 0 valid `[LEDGER EV-...]` tokens."
        )

    # 3. Unresolved [IDE-CHECK FAIL] on staged src/ files during an active session
    #    (exempt valid BLOCKED WIP commits on task/* so escalations never deadlock)
    blocked_wip = staged and is_blocked_wip_commit(current_git_branch(), staged_task_blobs)
    if active_sid and active_entries and src_paths and not blocked_wip:
        broken = set(tl.unresolved_ide_failures(active_entries, check_exists=check_ide_exists))
        staged_broken = sorted(p for p in src_paths if p in broken)
        if staged_broken:
            errors.append(
                "UNRESOLVED_IDE_CHECK: Staged src/ file(s) still have FAIL as latest [IDE-CHECK] in active session "
                f"`{active_sid}`: {', '.join(staged_broken)}"
            )

    # 4. Frozen-test integrity check on staged test files
    if staged and test_paths:
        policy = collect_frozen_test_policy(
            staged_task_blobs=staged_task_blobs,
            active_entries=active_entries,
        )
        for tpath in test_paths:
            added, removed = get_staged_diff_lines(tpath)
            enforce_harness = policy["has_developer_task"] or (tpath in policy["session_edited_paths"])
            errors.extend(
                check_frozen_test_diff(
                    rel_path=tpath,
                    added_lines=added,
                    removed_lines=removed,
                    is_modified_existing=(tpath in modified_paths),
                    authorized_patterns=policy["authorized_patterns"],
                    self_unlocked_patterns=policy["self_unlocked_patterns"],
                    has_test_changes_justification=policy["has_test_changes_justification"],
                    enforce_harness_freeze=enforce_harness,
                )
            )

    return errors, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify tool evidence receipts against .supervisor/ledger/.")
    parser.add_argument("--staged", action="store_true", help="Verify staged git changes (pre-commit mode).")
    parser.add_argument("--files", nargs="*", default=[], help="Explicit markdown/source files to verify.")
    parser.add_argument("--ledger-dir", default="", help="Optional override for ledger directory (testing).")
    parser.add_argument("--active-window-minutes", type=int, default=180)
    parser.add_argument("--require-session", action="store_true", help="Treat latest ledger as active regardless of age.")
    parser.add_argument(
        "--check-blocked-wip",
        action="store_true",
        help="Exit 0 iff committing a valid BLOCKED WIP escalation on a task/* branch; else exit 1.",
    )
    parser.add_argument(
        "--check-submit-verified",
        action="store_true",
        help="Exit 0 iff committing a verified task-cli.py submit code commit matching a fresh receipt; else exit 1.",
    )
    parser.add_argument("--repo-root", default="", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.check_blocked_wip:
        branch = current_git_branch()
        staged_tasks = {
            p: read_staged_blob(p)
            for p in get_staged_paths()
            if p.startswith("tasks/") and p.endswith(".md")
        }
        return 0 if is_blocked_wip_commit(branch, staged_tasks) else 1

    if args.check_submit_verified:
        repo_root = Path(args.repo_root).resolve() if args.repo_root else None
        ledger_dir = Path(args.ledger_dir) if args.ledger_dir else None
        return 0 if is_submit_verified_commit(root=repo_root, ledger_dir=ledger_dir) else 1

    ledger_dir = Path(args.ledger_dir) if args.ledger_dir else None
    staged = args.staged or not args.files

    errors, stats = verify_workspace(
        staged=staged,
        files=args.files,
        ledger_dir=ledger_dir,
        active_window_minutes=args.active_window_minutes,
        require_session=args.require_session,
    )

    if errors:
        print(f"Tool Evidence Ledger verification FAILED ({len(errors)} issue(s)):")
        for err in errors:
            print(f"  - {err}")
        return 1

    print(
        f"Tool Evidence Ledger verification PASSED "
        f"(files={stats['files_checked']}, tokens_verified={stats['tokens_verified']}, "
        f"active_session_entries={stats['active_session_entries']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
