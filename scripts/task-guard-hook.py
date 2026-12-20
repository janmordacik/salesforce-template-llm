#!/usr/bin/env python3
"""Qwen Code PreToolUse guardrail enforcing deterministic task-cli.py usage.

Blocks local agents from directly editing task records / global ops dashboards,
performing task state transitions, committing, or running forbidden raw git ops.
Read-only task status and metrics commands remain available.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402
import task_run_tracker as trt  # noqa: E402
import tool_ledger as tl  # noqa: E402

_DEFAULT_HC = hc.load_harness_config(ROOT)

MAX_CONSEC_TASK_CLI_FAILS = 3
MAX_CONSEC_TASK_CLI_FAILS_WITH_EDITS = 6
MAX_CONSEC_SHELL_FAILS = 6
MAX_CONSEC_SHELL_FAILS_WITH_EDITS = 12
MAX_CONSEC_VERIFY_FAILS_BEFORE_PLAN = 3

FORBIDDEN_EDIT_FILES = set(_DEFAULT_HC.forbidden_edit_files)
FORBIDDEN_EDIT_PREFIXES = _DEFAULT_HC.forbidden_edit_prefixes
MASTER_PROTECTED_PREFIXES = _DEFAULT_HC.master_protected_prefixes

TASK_FAMILY_PREFIX_RE = re.compile(r"^(?P<root>\d{14})(?:-(?P<sequence>\d{2}))?-")
TASK_FAMILY_FILENAME_RE = re.compile(
    r"^(?P<root>\d{14})(?:-(?P<sequence>\d{2}))?-(?:bugfix|feature|improvement|research)-",
    re.IGNORECASE,
)
TASK_FAMILY_STATE_RE = re.compile(r"^- state:\s*(\S+)\s*$", re.MULTILINE)
TASK_FAMILY_PARENT_RE = re.compile(r"^- parent:\s*(\S+)\s*$", re.MULTILINE)
TASK_FAMILY_KIND_RE = re.compile(r"^- subtask_kind:\s*(\S+)\s*$", re.MULTILINE)
TASK_FAMILY_TRIGGER_RE = re.compile(r"^- plan_trigger:\s*(\S+)\s*$", re.MULTILINE)
TASK_FAMILY_TERMINAL_STATES = {"SUBTASK_DONE", "PENDING_CHANGE", "DONE"}
TASK_FAMILY_KNOWN_STATES = TASK_FAMILY_TERMINAL_STATES | {"READY", "IN_PROGRESS", "BLOCKED"}
SUBTASK_SHELL_COMMAND_RE = re.compile(
    r"^\s*(?:npm(?:\.cmd)?\s+run\s+task:subtask-(?P<npm>plan|create-batch|create|next|done)"
    r"|python3?\s+scripts[/\\]task-cli\.py\s+subtask-(?P<python>plan|create-batch|create|next|done))\b",
    re.IGNORECASE,
)
SUBTASK_FENCE_SHELL_OPERATOR_RE = re.compile(r"(?:;|&&|\|\||\||[<>`&]|\$\(|\r|\n)")
BENIGN_STDERR_REDIRECT_RE = re.compile(r"(?:^|\s)2>&1(?=\s|$)")
SUBTASK_FENCE_UNSAFE_ARGUMENT_RE = re.compile(r"(?:--output(?:=|\s)|(?:^|\s)-o(?:\s|$)|--pre(?:=|\s))", re.IGNORECASE)


def _strip_benign_stderr_redirect(command: str) -> str:
    """Remove harmless `2>&1` stderr-to-stdout merges before shell-operator checks."""
    return BENIGN_STDERR_REDIRECT_RE.sub(" ", command).strip()


def _strip_quoted_strings(command: str) -> str:
    """Replace contents of balanced single/double-quoted literals with spaces for operator checks.

    Preserves `$()` and backticks anywhere (including inside double quotes) and returns the
    original command unchanged if quotes are unbalanced so shell injection stays blocked.
    """
    if "$(" in command or "`" in command or "\n" in command or "\r" in command:
        return command
    out: list[str] = []
    quote: str | None = None
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if quote is None:
            if ch in ("'", '"'):
                quote = ch
                out.append(ch)
            else:
                out.append(ch)
            i += 1
            continue
        if quote == '"' and ch == "\\" and i + 1 < n:
            out.append("  ")
            i += 2
            continue
        if ch == quote:
            quote = None
            out.append(ch)
        else:
            out.append(" ")
        i += 1
    if quote is not None:
        return command
    return "".join(out)


def _build_subtask_readonly_re(cfg: hc.HarnessConfig) -> re.Pattern[str]:
    base = [
        r"git\s+(?:status|diff|show|log)\b",
        r"git\s+branch\s+--show-current\b",
        r"rg\b",
        r"Select-String\b",
        r"Get-Content\b",
        r"Get-ChildItem\b",
        r"type\b",
        r"cat\b",
        r"ls\b",
        r"dir\b",
        r"pwd\b",
        r"npm(?:\.cmd)?\s+test\b",
        r"npm(?:\.cmd)?\s+run\s+(?:out|task:status|verify|validate(?::[\w-]+)?|lint|test(?::[\w-]+)?|check:toolchain)\b",
        r"python3?\s+(?:test[/\\]test_[\w.-]+\.py|scripts[/\\](?:out-view\.py|verify\.py|validate-workbench\.py|verify-tool-ledger\.py))\b",
    ]
    extra = [p for p in cfg.readonly_subtask_patterns if p.strip()]
    return re.compile(r"^\s*(?:" + "|".join(base + extra) + r")", re.IGNORECASE)


SUBTASK_FENCE_READ_ONLY_SHELL_RE = _build_subtask_readonly_re(_DEFAULT_HC)
OUT_VIEW_CLI_RE = re.compile(
    r"^\s*(?:npm(?:\.cmd)?\s+run\s+out\b|python3?\s+scripts[/\\]out-view\.py\b)",
    re.IGNORECASE,
)
SHELL_TOOL_OUT_PATH_RE = re.compile(r"(?:^|[\s'\"/\\=])\.tool-out(?:[/\\]|$|\b)", re.IGNORECASE)
PLANNING_BATCH_FILE_REL = ".qwen/subtask-plan.json"
VERIFY_TRACKED_CMD_RE = _DEFAULT_HC.verify_tracked_cmd_re

SCRIPT_EXT_RE = re.compile(r"\.(?:py|ps1|sh|bat|cmd)$", re.IGNORECASE)

SHELL_OPERATOR_CLI_RE = re.compile(
    r"(?:\bnpm(?:\.cmd)?\s+run\s+(?:task:(?:accept|requeue)|deploy:org)\b"
    r"|\bpython3?\s+scripts[/\\]task-cli\.py\s+(?:accept|requeue)\b"
    r"|\bpython3?\s+scripts[/\\]validate-org\.py\b[^\n]*--deploy\b)",
    re.IGNORECASE,
)
SHELL_TASK_CLI_RE = re.compile(
    r"^\s*(?:(?:cd(?:\s+/d)?|Set-Location)\s+[^&;]+\s*(?:&&|;)\s*)?"
    r"(?:python3?\s+scripts[/\\]task-cli\.py\s+(?:status|claim|submit|block|subtask-(?:plan|create-batch|create|next|done))"
    r"|npm(?:\.cmd)?\s+run\s+(?:task:(?:status|claim|submit|block|subtask-(?:plan|create-batch|create|next|done))|stats:))\b",
    re.IGNORECASE,
)
SHELL_PARENT_SUBMIT_RE = re.compile(
    r"^\s*(?:npm(?:\.cmd)?\s+run\s+task:submit|python3?\s+scripts[/\\]task-cli\.py\s+submit)\b",
    re.IGNORECASE,
)
SHELL_CLAIM_CLI_RE = re.compile(
    r"(?:\bnpm(?:\.cmd)?\s+run\s+task:claim\b|\bpython3?\s+scripts[/\\]task-cli\.py\s+claim\b)",
    re.IGNORECASE,
)
SHELL_SUBTASK_CLI_RE = re.compile(
    r"^\s*(?:npm(?:\.cmd)?\s+run\s+task:subtask-(?:plan|create-batch|create|next|done)"
    r"|python3?\s+scripts[/\\]task-cli\.py\s+subtask-(?:plan|create-batch|create|next|done))\b",
    re.IGNORECASE,
)
SHELL_SUBTASK_TOKEN_RE = re.compile(
    r"\b(?:task:subtask-(?:plan|create-batch|create|next|done)|task-cli\.py\b[^\r\n]*\bsubtask-(?:plan|create-batch|create|next|done))\b",
    re.IGNORECASE,
)
SHELL_GIT_MV_TASKS_RE = re.compile(r"\bgit\s+mv\b[^\n]*\btasks[/\\]", re.IGNORECASE)
SHELL_GIT_AMEND_RE = re.compile(r"\bgit\s+commit\b[^\n]*--amend\b", re.IGNORECASE)
SHELL_GIT_NO_VERIFY_RE = re.compile(r"\bgit\s+commit\b[^\n]*(?:--no-verify\b|(?:\s|^)-n\b)", re.IGNORECASE)
SHELL_GIT_COMMIT_RE = re.compile(r"\bgit\s+commit\b", re.IGNORECASE)
SHELL_GIT_PUSH_RE = re.compile(r"\bgit\s+push\b", re.IGNORECASE)
SHELL_GIT_FORCE_RE = re.compile(
    r"\bgit\s+(?:branch\s+[^\n]*(?:-f\b|--force\b|-D\b)|reset\s+[^\n]*--hard\b|filter-branch\b)",
    re.IGNORECASE,
)
SHELL_GIT_BRANCH_OR_MERGE_RE = re.compile(
    r"\bgit\s+(?:merge|rebase|cherry-pick)\b"
    r"|\bgit\s+checkout\s+(?:[^\n]*\s)?-[bB]\b"
    r"|\bgit\s+switch\s+(?:[^\n]*\s)?-[cC]\b"
    r"|\bgit\s+branch\s+(?:[^\n]*\s)?(?:-[dDfFmM]\b|--force\b|--delete\b)",
    re.IGNORECASE,
)
SHELL_HOOK_TAMPER_RE = re.compile(
    r"(?:scripts[/\\]githooks|\.githooks|pre-commit(?:\.bak)?|prepare-commit-msg|core\.hooksPath|hooks:off|git-hooks-toggle)",
    re.IGNORECASE,
)
SHELL_READONLY_HOOKS_PATH_RE = re.compile(
    r"^\s*git\s+config\s+(?:--show-origin\s+)?--get(?:-all)?\s+core\.hooksPath\s*$",
    re.IGNORECASE,
)
PROTECTED_CONFIG_TOKENS = (
    r"tasks[/\\]|ops[/\\]|worker[/\\]|scripts[/\\]|tools[/\\]|harness\.json|"
    r"\.githooks|\.gitleaks|\.qwen|\.supervisor|\.tool-out|"
    r"QWEN\.md|jest\.config\.js|eslint\.config\.js|package(?:-lock)?\.json|tsconfig[^\s]*\.json|"
    r"\.forceignore|sfdx-project\.json"
)
SHELL_FILE_MUTATE_PROTECTED_RE = re.compile(
    r"\b(?:move|mv|ren|rename|del|rm|erase|cp|copy|Move-Item|Remove-Item|Rename-Item|Copy-Item)\b"
    rf"[^\n]*(?:{PROTECTED_CONFIG_TOKENS})",
    re.IGNORECASE,
)
SHELL_TEMP_SCRIPT_RE = re.compile(
    r"\bpython3?\s+['\"]?(?!scripts[/\\]|test[/\\]|tools[/\\])(?:\.[/\\])?[A-Za-z0-9_.-]+\.py\b",
    re.IGNORECASE,
)
SHELL_INLINE_MUTATE_RE = re.compile(
    r"(?:\bpython3?\s+-[a-z]*c\b|\bnode\s+-[a-z]*e\b|\b(?:powershell|pwsh)\b[^\n]*-(?:c|command|enc|encodedcommand)\b|\b(?:perl|sed)\s+-[a-z]*i\b)"
    rf"[^\n]*(?:{PROTECTED_CONFIG_TOKENS}|githooks|allowed_test_edits|Completion\s+Record)",
    re.IGNORECASE,
)
SHELL_REDIRECT_OPS_RE = re.compile(
    rf"(?:>{{1,2}}|Set-Content|Out-File|Add-Content)[^\n]*(?:{PROTECTED_CONFIG_TOKENS}|STATUS\.md|KANBAN\.md|JOURNAL\.md|STATS\.md)",
    re.IGNORECASE,
)


def current_git_branch(root: Path = ROOT) -> str:
    """Fast branch lookup from .git/HEAD (no subprocess needed for normal repos)."""
    git_entry = root / ".git"
    head_file = git_entry / "HEAD" if git_entry.is_dir() else None
    if head_file and head_file.is_file():
        try:
            text = head_file.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("ref: refs/heads/"):
                return text[len("ref: refs/heads/"):].strip()
        except OSError:
            pass
    return ""


def normalize_rel(file_path: str, root: Path = ROOT) -> str:
    if not file_path:
        return ""
    p = Path(file_path)
    try:
        if p.is_absolute():
            rel = p.resolve().relative_to(root.resolve()).as_posix()
        else:
            rel = file_path.replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            rel = rel.lstrip("/")
    except ValueError:
        rel = file_path.replace("\\", "/")
    return rel


def _is_within_root(file_path: str, root: Path = ROOT) -> bool:
    """Return True if file_path is empty or resolves inside root (blocks '../' traversal)."""
    if not file_path:
        return True
    p = Path(file_path)
    try:
        resolved = p.resolve() if p.is_absolute() else (root / p).resolve()
        resolved.relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _is_allowed_external_memory_path(file_path: str) -> bool:
    """Return True ONLY for Qwen project AutoMemory markdown files under ~/.qwen/projects/<slug>/memory/."""
    if not file_path:
        return False
    p = Path(file_path)
    if not p.is_absolute():
        return False
    try:
        resolved = p.resolve()
    except OSError:
        return False
    if resolved.suffix.lower() != ".md":
        return False
    roots: list[Path] = [Path.home() / ".qwen" / "projects"]
    qwen_home = os.environ.get("QWEN_HOME")
    if qwen_home:
        roots.append(Path(qwen_home) / "projects")
    for base in roots:
        try:
            rel = resolved.relative_to(base.resolve())
        except (OSError, ValueError):
            continue
        parts = [part.lower() for part in rel.parts]
        # Require <project-slug>/memory/<file...>.md (never settings.json or arbitrary files)
        if len(parts) >= 3 and parts[0] and parts[1] == "memory":
            return True
    return False


def _task_subtask_write_fence(root: Path, root_id: str) -> str | None:
    """Return a write fence while a planner/work child must be selected or family state is invalid."""
    records: dict[str, dict[str, str]] = {}
    for queue in ("todo", "active", "done"):
        queue_dir = root / "tasks" / queue
        if not queue_dir.is_dir():
            continue
        for path in sorted(queue_dir.glob("*.md")):
            prefix = TASK_FAMILY_PREFIX_RE.match(path.name)
            if not prefix or prefix.group("root") != root_id:
                continue
            filename = TASK_FAMILY_FILENAME_RE.match(path.name)
            if not filename or filename.group("root") != root_id:
                return f"SUBTASK_STATE_CONFLICT: malformed task filename '{path.name}' in family {root_id}."
            sequence = filename.group("sequence")
            task_id = f"{root_id}-{sequence}" if sequence else root_id
            if task_id in records:
                return f"SUBTASK_STATE_CONFLICT: task '{task_id}' appears in multiple queues."
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                return f"SUBTASK_STATE_CONFLICT: cannot read task '{path.name}' ({exc})."
            header = text.partition("\n## ")[0]
            state_match = TASK_FAMILY_STATE_RE.search(header)
            parent_match = TASK_FAMILY_PARENT_RE.search(header)
            kind_match = TASK_FAMILY_KIND_RE.search(header)
            trigger_match = TASK_FAMILY_TRIGGER_RE.search(header)
            state = state_match.group(1) if state_match else ""
            parent = parent_match.group(1) if parent_match else ""
            kind = kind_match.group(1).lower() if kind_match else "work"
            plan_trigger = trigger_match.group(1).lower() if trigger_match else ""
            if state not in TASK_FAMILY_KNOWN_STATES:
                return f"SUBTASK_STATE_CONFLICT: task '{task_id}' has missing or unknown state '{state}'."
            records[task_id] = {
                "queue": queue,
                "state": state,
                "parent": parent,
                "kind": kind,
                "plan_trigger": plan_trigger,
            }

    if not records:
        return None
    root_record = records.get(root_id)
    child_ids = [task_id for task_id in records if task_id != root_id]
    if not child_ids:
        return None
    if root_record is None:
        return f"SUBTASK_STATE_CONFLICT: child records exist but root task '{root_id}' is missing."
    if root_record["queue"] != "active" or root_record["state"] != "IN_PROGRESS":
        return f"SUBTASK_STATE_CONFLICT: root task '{root_id}' must remain IN_PROGRESS in tasks/active/."

    children_by_parent: dict[str, list[str]] = {}
    for task_id in child_ids:
        record = records[task_id]
        parent = record["parent"]
        if parent not in records or parent == task_id:
            return f"SUBTASK_STATE_CONFLICT: child '{task_id}' has missing or invalid parent '{parent}'."
        if not (parent == root_id or re.fullmatch(rf"{re.escape(root_id)}-\d{{2}}", parent)):
            return f"SUBTASK_STATE_CONFLICT: child '{task_id}' points outside task family '{root_id}'."
        if record["state"] == "READY" and record["queue"] != "todo":
            return f"SUBTASK_STATE_CONFLICT: READY child '{task_id}' is not in tasks/todo/."
        if record["state"] == "IN_PROGRESS" and record["queue"] != "active":
            return f"SUBTASK_STATE_CONFLICT: IN_PROGRESS child '{task_id}' is not in tasks/active/."
        children_by_parent.setdefault(parent, []).append(task_id)

        seen: set[str] = set()
        cursor = task_id
        while cursor != root_id:
            if cursor in seen:
                return f"SUBTASK_STATE_CONFLICT: parent cycle detected at '{cursor}'."
            seen.add(cursor)
            next_parent = records[cursor]["parent"]
            if next_parent not in records:
                return f"SUBTASK_STATE_CONFLICT: child '{cursor}' has missing ancestor '{next_parent}'."
            cursor = next_parent

    for parent_id, child_list in children_by_parent.items():
        if records[parent_id]["state"] in TASK_FAMILY_TERMINAL_STATES:
            if any(records[child_id]["state"] not in TASK_FAMILY_TERMINAL_STATES for child_id in child_list):
                return f"SUBTASK_STATE_CONFLICT: terminal task '{parent_id}' has an open child."

    open_children = [task_id for task_id in child_ids if records[task_id]["state"] not in TASK_FAMILY_TERMINAL_STATES]
    if not open_children:
        return None

    has_planning_record = any(records[task_id]["kind"] == "planning" for task_id in child_ids)
    open_planners = [task_id for task_id in open_children if records[task_id]["kind"] == "planning"]
    if len(open_planners) > 1:
        return f"SUBTASK_STATE_CONFLICT: multiple recovery planners are open ({', '.join(sorted(open_planners))})."
    if open_planners:
        planner_id = open_planners[0]
        if records[planner_id].get("plan_trigger") == "verify_failures":
            return (
                f"PLANNING_ONLY: failure-triggered planner '{planner_id}' is {records[planner_id]['state']} "
                "(auto-created after repeated verification failures). Step 1: run `npm run task:subtask-next` first; "
                "Step 2: inspect logs via `npm run out -- errors latest`; Step 3: write 2-10 flat JSON objects "
                "(allowed keys ONLY: `title`, `artifact` [repo-relative file path, e.g. `src/path/File.ext`, not a directory], "
                "`acceptance`, optional `description`, `estimated_lines`) to `.qwen/subtask-plan.json`; "
                "Step 4: run `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json` (no `cd` or `&&`); "
                f"Step 5: close the planner with `npm run task:subtask-done -- {planner_id}` (no `--summary`) before editing "
                "project files (`NO_SPLIT_REQUIRED` is disabled for failure-triggered planners)."
            )
        return (
            f"PLANNING_ONLY: recovery planner '{planner_id}' is {records[planner_id]['state']}. "
            "Step 1: run `npm run task:subtask-next`; Step 2: write 2-10 flat JSON objects "
            "(allowed keys ONLY: `title`, `artifact` [repo-relative file path, e.g. `src/path/File.ext`, not a directory], "
            "`acceptance`, optional `description`, `estimated_lines`) to `.qwen/subtask-plan.json` and run "
            "`npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json` (no `cd` or `&&`); "
            f"Step 3: close it with `npm run task:subtask-done -- {planner_id}` (no `--summary`, or "
            "`--summary \"NO_SPLIT_REQUIRED: <reason>\"` only if skipping split) before editing project files."
        )

    leaves = [task_id for task_id in open_children if not children_by_parent.get(task_id)]
    active_leaves = [
        task_id for task_id in leaves
        if records[task_id]["state"] == "IN_PROGRESS" and records[task_id]["queue"] == "active"
    ]
    if len(active_leaves) == 1:
        return None
    if len(active_leaves) > 1:
        return f"SUBTASK_STATE_CONFLICT: multiple active work leaves exist ({', '.join(sorted(active_leaves))})."
    recovery_note = " RECOVERY_BATCH_PENDING: use task:subtask-next; do not extend the completed recovery batch." if has_planning_record else ""
    return (
        "SUBTASK_SELECTION_REQUIRED: open work children exist but no active leaf is selected. "
        f"{recovery_note} Run `npm run task:subtask-next` and edit only the printed IN_PROGRESS leaf."
    )


def _subtask_fence_allows_shell(command: str, fence_reason: str) -> bool:
    """Allow only direct recovery CLI calls and known read/test commands while implementation is fenced."""
    cleaned_cmd = _strip_benign_stderr_redirect(command)
    operator_view = _strip_quoted_strings(cleaned_cmd) if OUT_VIEW_CLI_RE.match(cleaned_cmd) else cleaned_cmd
    if SUBTASK_FENCE_SHELL_OPERATOR_RE.search(operator_view) or SUBTASK_FENCE_UNSAFE_ARGUMENT_RE.search(cleaned_cmd):
        return False
    child_match = SUBTASK_SHELL_COMMAND_RE.match(cleaned_cmd)
    if child_match:
        child_command = (child_match.group("npm") or child_match.group("python") or "").lower()
        if fence_reason.startswith("PLANNING_ONLY:"):
            return child_command in {"plan", "next", "create-batch", "done"}
        if fence_reason.startswith("SUBTASK_SELECTION_REQUIRED:") and child_command == "create":
            return "RECOVERY_BATCH_PENDING:" not in fence_reason
        return child_command in {"plan", "next"}
    if not SUBTASK_FENCE_READ_ONLY_SHELL_RE.match(cleaned_cmd):
        return False
    lowered = cleaned_cmd.lower()
    if re.match(r"^\s*rg\b", lowered) and re.search(r"(?:--pre(?:=|\s)|--replace(?:=|\s)|-r\s+)", lowered):
        return False
    return True


def _count_transcript_user_messages(transcript_path: str | None) -> int | None:
    """Count top-level user turns in a Qwen Code JSONL transcript, or None if unavailable."""
    if not transcript_path:
        return None
    p = Path(str(transcript_path))
    if not p.is_file():
        return None
    count = 0
    try:
        with p.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"user"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and rec.get("type") == "user" and not rec.get("isSidechain"):
                    count += 1
    except OSError:
        return None
    return count


def _cb_state_path(session_id: str, ledger_dir: Path | None = None) -> Path:
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    return base / f"{tl.sanitize_session_id(str(session_id))}.cb-state.json"


def _load_cb_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cb_state(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        pass


def check_circuit_breaker(
    session_id: str | None,
    *,
    ledger_dir: Path | None = None,
    transcript_path: str | None = None,
    max_task_cli_fails: int = MAX_CONSEC_TASK_CLI_FAILS,
    max_task_cli_fails_with_edits: int = MAX_CONSEC_TASK_CLI_FAILS_WITH_EDITS,
    max_shell_fails: int = MAX_CONSEC_SHELL_FAILS,
    max_shell_fails_with_edits: int = MAX_CONSEC_SHELL_FAILS_WITH_EDITS,
) -> dict | None:
    """Hard-stop the session after repeated consecutive CLI/shell failures to prevent retry loops.

    Distinguishes stagnant retry loops (no successful file edits between failures: trips fast at
    3 task-cli / 6 shell failures) from productive `edit -> npm run verify` convergence loops
    (higher upper cap: 6 task-cli / 12 shell failures). Also tracks the user-turn watermark in
    `<sid>.cb-state.json` so an explicit user resume message (e.g. "continue") cleanly unlocks a
    fresh failure window instead of permanently deadlocking the session.
    """
    if not session_id:
        return None
    entries = tl.load_session_entries(str(session_id), ledger_dir=ledger_dir)
    if not entries:
        return None

    state_path = _cb_state_path(str(session_id), ledger_dir=ledger_dir)
    state = _load_cb_state(state_path)
    baseline_seq = int(state.get("baseline_seq") or 0)
    user_msg_count = _count_transcript_user_messages(transcript_path)

    # If the circuit breaker previously tripped and the user has since sent a new message,
    # advance the baseline past the tripped failure seq so the user can cleanly resume work.
    tripped_at_seq = int(state.get("tripped_at_seq") or 0)
    tripped_user_msgs = state.get("tripped_user_msgs")
    if (
        user_msg_count is not None
        and tripped_at_seq > 0
        and tripped_user_msgs is not None
        and user_msg_count > int(tripped_user_msgs)
    ):
        baseline_seq = max(baseline_seq, tripped_at_seq)
        state = {"baseline_seq": baseline_seq}
        _save_cb_state(state_path, state)

    unedited_shell = 0
    total_shell = 0
    unedited_task_cli = 0
    total_task_cli = 0
    counting_task_cli = True
    seen_edit_ok = False
    last_fail_seq = 0

    for rec in reversed(entries):
        rec_seq = int(rec.get("seq") or 0)
        if rec_seq <= baseline_seq:
            break
        cat = rec.get("category")
        status = str(rec.get("status") or "").upper()
        if cat == "edit":
            if status in ("OK", "PASS"):
                seen_edit_ok = True
            continue
        if cat != "shell":
            continue
        if status != "FAIL":
            break
        if last_fail_seq == 0:
            last_fail_seq = rec_seq
        total_shell += 1
        if not seen_edit_ok:
            unedited_shell += 1
        target = str(rec.get("target") or "")
        if counting_task_cli:
            if SHELL_TASK_CLI_RE.search(target):
                total_task_cli += 1
                if not seen_edit_ok:
                    unedited_task_cli += 1
            else:
                counting_task_cli = False

    if (
        unedited_task_cli >= max_task_cli_fails
        or total_task_cli >= max_task_cli_fails_with_edits
        or unedited_shell >= max_shell_fails
        or total_shell >= max_shell_fails_with_edits
    ):
        if user_msg_count is not None and last_fail_seq > 0:
            _save_cb_state(
                state_path,
                {
                    "baseline_seq": baseline_seq,
                    "tripped_at_seq": last_fail_seq,
                    "tripped_user_msgs": user_msg_count,
                },
            )
        reason = (
            f"CIRCUIT_BREAKER: {unedited_task_cli} unedited ({total_task_cli} total) consecutive task-cli failure(s) / "
            f"{unedited_shell} unedited ({total_shell} total) consecutive shell failure(s) in session `{session_id}`. "
            "Stop retrying immediately and report the exact blocker to the user."
        )
        # Qwen Code PreToolUseHookOutput treats `decision: "block"` as `isDenied() === true`,
        # which downgrades `blockType` from `"stop"` to `"denied"` and prevents `hookStopReason`
        # from terminating the agent loop. Emit ONLY `continue: False` + `stopReason` for a true hard stop.
        return {
            "continue": False,
            "stopReason": reason,
        }
    return None


def _max_consec_verify_fails_before_plan() -> int:
    raw = os.environ.get("HARNESS_AUTO_PLAN_VERIFY_FAILS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return MAX_CONSEC_VERIFY_FAILS_BEFORE_PLAN


def count_consecutive_verify_failures(
    entries: list[dict],
    *,
    baseline_seq: int = 0,
) -> tuple[int, int, list[str]]:
    """Count consecutive verification/test command failures, ignoring read-only commands and edits.

    Only shell commands matching `VERIFY_TRACKED_CMD_RE` participate in the streak:
    intervening edits, `git status`/`git diff`, `npm run out`, `task:status`, etc. do NOT reset it.
    A passing verification command resets the streak to 0.
    """
    count = 0
    last_fail_seq = 0
    failed_cmds: list[str] = []
    for rec in reversed(entries):
        rec_seq = int(rec.get("seq") or 0)
        if rec_seq <= baseline_seq:
            break
        if rec.get("category") != "shell":
            continue
        target = str(rec.get("target") or "").strip()
        if not VERIFY_TRACKED_CMD_RE.search(target):
            continue
        status = str(rec.get("status") or "").upper()
        if status == "FAIL":
            if last_fail_seq == 0:
                last_fail_seq = rec_seq
            count += 1
            if len(failed_cmds) < 3:
                failed_cmds.append(target[:60])
        elif status in ("PASS", "OK"):
            break
    failed_cmds.reverse()
    return count, last_fail_seq, failed_cmds


def _has_open_subtask_children(root: Path, root_id: str) -> bool:
    """Return True if any child task of root_id is currently non-terminal (READY/IN_PROGRESS/BLOCKED)."""
    for queue in ("todo", "active"):
        queue_dir = root / "tasks" / queue
        if not queue_dir.is_dir():
            continue
        for path in queue_dir.glob("*.md"):
            match = TASK_FAMILY_FILENAME_RE.match(path.name)
            if not match or match.group("root") != root_id or not match.group("sequence"):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return True
            header = text.partition("\n## ")[0]
            st = TASK_FAMILY_STATE_RE.search(header)
            state = st.group(1) if st else ""
            if state not in TASK_FAMILY_TERMINAL_STATES:
                return True
    return False


def _invoke_verify_failure_subtask_plan(root: Path, *, trigger_key: str, reason: str) -> tuple[int, str]:
    script = root / "scripts" / "task-cli.py"
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--repo-root",
                str(root),
                "subtask-plan",
                "--trigger",
                "verify_failures",
                "--trigger-key",
                trigger_key,
                "--reason",
                reason[:240],
            ],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)[:160]
    output = (proc.stdout or proc.stderr or "").strip().splitlines()
    detail = output[-1][:240] if output else f"exit={proc.returncode}"
    return proc.returncode, detail


def maybe_auto_plan_on_verify_failures(
    session_id: str | None,
    *,
    root: Path,
    root_id: str,
    ledger_dir: Path | None = None,
    threshold: int | None = None,
) -> dict | None:
    """Auto-create a mandatory READY planning child after repeated verification failures in-session.

    Does NOT terminate the session or consume an unfinished-run strike; instead it creates a
    failure-triggered planning child so `_task_subtask_write_fence` immediately requires
    structured decomposition via `task:subtask-create-batch` (with `NO_SPLIT_REQUIRED` disabled).
    Returns a hard-stop dict ONLY if family capacity is exhausted (`SUBTASK_PLAN_CAPACITY_ERROR`).
    """
    if not session_id:
        return None
    if _find_active_task_file(root, root_id) is None:
        return None
    if _has_open_subtask_children(root, root_id):
        return None

    entries = tl.load_session_entries(str(session_id), ledger_dir=ledger_dir)
    if not entries:
        return None

    state_path = _cb_state_path(str(session_id), ledger_dir=ledger_dir)
    state = _load_cb_state(state_path)
    effective_baseline = max(
        int(state.get("baseline_seq") or 0),
        int(state.get("auto_plan_baseline_seq") or 0),
    )

    limit = threshold if threshold is not None else _max_consec_verify_fails_before_plan()
    fail_count, last_fail_seq, failed_cmds = count_consecutive_verify_failures(
        entries, baseline_seq=effective_baseline,
    )
    if fail_count < limit or last_fail_seq <= 0:
        return None

    reason = f"{fail_count} consecutive verification failures ({'; '.join(failed_cmds)})"
    trigger_key = f"{tl.sanitize_session_id(str(session_id))}:{last_fail_seq}"
    rc, detail = _invoke_verify_failure_subtask_plan(root, trigger_key=trigger_key, reason=reason)

    state["auto_plan_baseline_seq"] = last_fail_seq
    _save_cb_state(state_path, state)

    effective_ledger_dir = ledger_dir if ledger_dir is not None else (root / ".supervisor" / "ledger")
    if rc != 0 and trt.is_task_auto_blocked(root_id, ledger_dir=effective_ledger_dir):
        refreshed = trt.get_task_run_state(root_id, ledger_dir=effective_ledger_dir)
        escalation = str(refreshed.get("escalation_reason") or "SUBTASK_PLAN_CAPACITY_ERROR")
        return {
            "continue": False,
            "stopReason": (
                f"{escalation}: 'task/{root_id}' was locked during automatic verification-failure planning "
                f"and assigned to {refreshed.get('escalation_role', 'reviewer')}. {detail}"
            ),
        }
    return None


MAX_SESSION_COMPACTIONS = 2


def _max_session_compactions() -> int:
    raw = os.environ.get("HARNESS_MAX_SESSION_COMPACTIONS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return MAX_SESSION_COMPACTIONS


def check_post_compaction_halt(
    session_id: str | None,
    *,
    ledger_dir: Path | None = None,
) -> dict | None:
    """Hard-stop the session once compaction count reaches MAX_SESSION_COMPACTIONS (default 2).

    Compaction #1 is allowed to continue because `SessionStart(source="compact")` verbatim
    re-injects the active task spec, role rules, and live git WIP (Run 3h Epoch 1 had 0.0%
    tool-call stalls; narcolepsy started only in Epoch 3). Compaction #2+ hard-terminates
    the turn via `continue: False` (without `decision: "block"` -> Qwen Code `HOOK_STOPPED`).
    """
    if not session_id:
        return None
    if os.environ.get("HARNESS_ALLOW_POST_COMPACT", "").strip() == "1":
        return None
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    marker = base / f"{tl.sanitize_session_id(str(session_id))}.compacted.json"
    if not marker.exists():
        return None
    branch = ""
    session_count = 1
    branch_count = 1
    try:
        data = json.loads(marker.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            branch = str(data.get("branch") or "")
            session_count = int(data.get("session_compaction_count") or 1)
            branch_count = int(data.get("branch_compaction_count") or 1)
    except (OSError, ValueError, TypeError):
        pass
    if session_count < _max_session_compactions():
        return None
    branch_label = f"'{branch}'" if branch else "the active branch"
    if branch_count >= 2:
        guidance = (
            f"Repeated compaction (#{branch_count} on {branch_label}, #{session_count} in this session): "
            "escalate/split the task (task:block) or resume cleanly in a fresh session (0 tokens)."
        )
    else:
        guidance = (
            f"Compaction #{session_count} on {branch_label}: "
            "WIP files are preserved on disk. Resume in a fresh session (0 tokens) reading tasks/active/ + git diff."
        )
    reason = (
        f"COMPACTION_STOP: SESSION TERMINATED — DO NOT CALL ANY MORE TOOLS (session `{session_id}`). "
        f"{guidance} Tell the user to open a NEW chat session and end with [END_TURN]."
    )
    # Omit `decision: "block"` — in Qwen Code PreToolUse, `decision: "block"` overrides
    # `continue: false` (`blockType: "denied"` instead of `"stop"`), allowing infinite retry loops.
    return {
        "continue": False,
        "stopReason": reason,
    }


TASK_BRANCH_RE = re.compile(r"^task/(\d{14})$")


def _find_active_task_file(root: Path, task_id: str) -> Path | None:
    active_dir = root / "tasks" / "active"
    if not active_dir.is_dir():
        return None
    filename_re = re.compile(r"^(\d{14})-(?:bugfix|feature|improvement|research)-")
    matches = [
        path for path in sorted(active_dir.glob("*.md"))
        if (match := filename_re.match(path.name)) is not None and match.group(1) == task_id
    ]
    return matches[0] if matches else None


def _invoke_subtask_plan(root: Path) -> str:
    """Run the deterministic CLI recovery after the first supported unfinished halt."""
    script = root / "scripts" / "task-cli.py"
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "--repo-root", str(root), "subtask-plan"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Planning-child recovery will retry on resume ({str(exc)[:120]})."
    output = (proc.stdout or proc.stderr or "").strip().splitlines()
    detail = output[-1][:240] if output else f"exit={proc.returncode}"
    if proc.returncode == 0:
        return f"Planning-child recovery: {detail}"
    return f"Planning-child recovery will retry on resume ({detail})."


def _record_halt_and_maybe_auto_block(
    halt_result: dict,
    *,
    halt_kind: str,
    session_id: str | None,
    transcript_path: str | None,
    root: Path,
    ledger_dir: Path | None,
    active_branch: str,
) -> dict:
    """Record an unfinished run and hard-stop/escalate at the fixed two-run threshold."""
    m = TASK_BRANCH_RE.match(active_branch or "")
    if not m:
        return halt_result

    task_id = m.group(1)
    sid = str(session_id or "").strip()
    stop_reason = str(halt_result.get("stopReason") or "")
    effective_ledger_dir = ledger_dir if ledger_dir is not None else (root / ".supervisor" / "ledger")

    if sid:
        # A run is one local-agent session. A second halt source in that same session
        # must not consume the one permitted fresh-session retry.
        run_key = sid
    elif halt_kind == "compaction_halt":
        run_key = "nosid:compact"
    else:
        user_msgs = _count_transcript_user_messages(transcript_path)
        run_key = f"nosid:turn{user_msgs}:cb" if user_msgs is not None else "nosid:cb"

    run_state = trt.record_unfinished_run(
        task_id=task_id,
        branch=active_branch,
        session_id=sid,
        reason=halt_kind,
        detail=stop_reason,
        run_key=run_key,
        root=root,
        ledger_dir=effective_ledger_dir,
    )

    count = run_state["count"]
    limit = run_state["limit"]
    if not run_state["should_auto_block"]:
        planning_note = ""
        if count == 1 and halt_kind in ("circuit_breaker", "compaction_halt"):
            planning_note = _invoke_subtask_plan(root)
            refreshed = trt.get_task_run_state(task_id, ledger_dir=effective_ledger_dir)
            if refreshed.get("auto_blocked_at"):
                escalation = str(refreshed.get("escalation_reason") or "SUBTASK_PLAN_CAPACITY_ERROR")
                return {
                    "continue": False,
                    "stopReason": (
                        f"{escalation}: '{active_branch}' was locked during recovery planning and assigned to "
                        f"{refreshed.get('escalation_role', 'reviewer')}. {planning_note} Reviewer action is required."
                    ),
                }
        return {
            "continue": False,
            "stopReason": (
                f"{stop_reason} [Unfinished run {count}/{limit} on '{active_branch}'; "
                "one fresh session may retry with the saved task state. A second unfinished run "
                "hard-stops and routes the task to reviewer. "
                f"{planning_note or 'No recovery planning was needed.'}]"
            ),
        }

    if run_state["already_auto_blocked"]:
        return {
            "continue": False,
            "stopReason": (
                f"REPEATED_UNFINISHED_RUNS: '{active_branch}' is already hard-stopped after "
                f"{count} unfinished runs and assigned to reviewer. Reviewer action "
                "is required before this task can run again."
            ),
        }

    reasons_str = "+".join(run_state["reasons"]) or halt_kind
    blocker_msg = f"REPEATED_UNFINISHED_RUNS ({count}/{limit}): {reasons_str}"
    task_file = _find_active_task_file(root, task_id)
    task_rel = f"tasks/active/{task_file.name}" if task_file else ""
    task_text = task_file.read_text(encoding="utf-8", errors="replace") if task_file else ""

    # Persist the lock first. This path deliberately does not invoke task-cli block or create a Git commit.
    trt.mark_task_auto_blocked(task_id, ledger_dir=effective_ledger_dir)
    try:
        metrics = trt.collect_blocked_task_metrics(
            root=root,
            task_id=task_id,
            task_rel=task_rel,
            task_text=task_text,
            blocker=blocker_msg,
            trigger="auto_escalation",
            ledger_dir=effective_ledger_dir,
            session_id=sid or None,
            auto_block_committed=False,
        )
        metrics["event_key"] = f"{task_id}:{run_key}"
        trt.append_blocked_task_metrics(metrics, ledger_dir=effective_ledger_dir)
    except Exception as exc:
        metrics_note = f"Planning metrics write failed: {str(exc)[:160]}."
    else:
        metrics_note = "Planning metrics recorded."

    return {
        "continue": False,
        "stopReason": (
            f"REPEATED_UNFINISHED_RUNS: hard-stopped '{active_branch}' after {count}/{limit} unfinished "
            f"runs ({reasons_str}) and routed it to reviewer. {metrics_note} "
            "No repository commit was made. Reviewer action is required before this task can run again."
        ),
    }


def check_pre_tool_use(
    payload: dict,
    *,
    root: Path = ROOT,
    ledger_dir: Path | None = None,
    branch: str | None = None,
) -> dict | None:
    tool_name = str(payload.get("tool_name") or "").strip()
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    active_branch = branch if branch is not None else current_git_branch(root)
    is_edit_tool = tool_name in ("edit", "write_file", "replace", "Edit", "Write")
    edit_path = str(tool_input.get("file_path") or tool_input.get("path") or "")
    is_allowed_external_memory = bool(
        is_edit_tool
        and edit_path
        and not _is_within_root(edit_path, root=root)
        and _is_allowed_external_memory_path(edit_path)
    )

    task_branch_match = TASK_BRANCH_RE.match(active_branch or "")
    if task_branch_match and not is_allowed_external_memory:
        task_id = task_branch_match.group(1)
        run_state = trt.get_task_run_state(task_id, ledger_dir=ledger_dir)
        runs = run_state.get("runs") if isinstance(run_state.get("runs"), list) else []
        unfinished_count = int(run_state.get("consecutive_unfinished") or len(runs))
        sid = str(payload.get("session_id") or "").strip()

        if trt.is_task_auto_blocked(task_id, ledger_dir=ledger_dir):
            return {
                "continue": False,
                "stopReason": (
                    f"{run_state.get('escalation_reason', 'REPEATED_UNFINISHED_RUNS')}: task '{active_branch}' "
                    f"is assigned to {run_state.get('escalation_role', 'reviewer')} and locked. "
                    "A reviewer must requeue or otherwise resolve it before another local-agent run."
                ),
            }

        if unfinished_count >= trt.max_unfinished_runs():
            trt.mark_task_auto_blocked(task_id, ledger_dir=ledger_dir)
            refreshed = trt.get_task_run_state(task_id, ledger_dir=ledger_dir)
            return {
                "continue": False,
                "stopReason": (
                    f"REPEATED_UNFINISHED_RUNS: task '{active_branch}' reached "
                    f"{unfinished_count}/{trt.max_unfinished_runs()} unfinished runs and is assigned to "
                    f"{refreshed.get('escalation_role', 'reviewer')}. Reviewer action is required."
                ),
            }

    # Post-compaction halt applies to ALL PreToolUse-matched tools (including MCP/tool_call)
    # so the first post-compaction tool attempt hard-terminates the turn immediately.
    compacted_halt = check_post_compaction_halt(payload.get("session_id"), ledger_dir=ledger_dir)
    if compacted_halt:
        return _record_halt_and_maybe_auto_block(
            compacted_halt,
            halt_kind="compaction_halt",
            session_id=payload.get("session_id"),
            transcript_path=payload.get("transcript_path"),
            root=root,
            ledger_dir=ledger_dir,
            active_branch=active_branch,
        )

    if task_branch_match and not is_allowed_external_memory and unfinished_count == 1 and sid:
        latest_session_id = str(runs[-1].get("session_id") or "") if runs and isinstance(runs[-1], dict) else ""
        if sid == latest_session_id:
            return {
                "continue": False,
                "stopReason": (
                    f"UNFINISHED_RUN_SESSION_CLOSED: Unfinished run 1/{trt.max_unfinished_runs()} for "
                    f"'{active_branch}' was recorded in session '{sid}'. This session is closed; "
                    "open one fresh session with the saved task state. A second unfinished run routes "
                    "the task to reviewer."
                ),
            }

    is_shell_tool = tool_name in ("run_shell_command", "Bash", "Shell")
    if is_shell_tool or (is_edit_tool and not is_allowed_external_memory):
        tripped = check_circuit_breaker(
            payload.get("session_id"),
            ledger_dir=ledger_dir,
            transcript_path=payload.get("transcript_path"),
        )
        if tripped:
            return _record_halt_and_maybe_auto_block(
                tripped,
                halt_kind="circuit_breaker",
                session_id=payload.get("session_id"),
                transcript_path=payload.get("transcript_path"),
                root=root,
                ledger_dir=ledger_dir,
                active_branch=active_branch,
            )

    subtask_fence = None
    if task_branch_match and not is_allowed_external_memory:
        auto_plan_stop = maybe_auto_plan_on_verify_failures(
            payload.get("session_id"),
            root=root,
            root_id=task_branch_match.group(1),
            ledger_dir=ledger_dir,
        )
        if auto_plan_stop:
            return auto_plan_stop
        subtask_fence = _task_subtask_write_fence(root, task_branch_match.group(1))

    if subtask_fence and (tool_name == "tool_call" or tool_name.startswith("mcp__")):
        return {
            "decision": "block",
            "reason": (
                f"{subtask_fence} MCP calls are unavailable while this task-family write fence is active. "
                "Use local read, diff, test, validation, and recovery CLI tools."
            ),
        }

    if tool_name in ("edit", "write_file", "replace", "Edit", "Write"):
        cfg = hc.load_harness_config(root)
        raw_path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        if raw_path and not _is_within_root(raw_path, root=root):
            if _is_allowed_external_memory_path(raw_path):
                return None
            return {
                "decision": "block",
                "reason": (
                    f"Direct edit/write to '{raw_path}' outside repository workspace '{root}' is blocked by harness policy "
                    "(including OS temp directories and '..' path traversal). "
                    "Keep all source edits and test/verification artifacts inside the repository workspace."
                ),
            }
        rel = normalize_rel(raw_path, root=root)
        low = rel.lower()
        if (
            low == PLANNING_BATCH_FILE_REL
            and _is_within_root(raw_path, root=root)
            and subtask_fence
            and subtask_fence.startswith("PLANNING_ONLY:")
        ):
            return None
        if low in cfg.forbidden_edit_files or any(low.startswith(pref) for pref in cfg.forbidden_edit_prefixes):
            return {
                "decision": "block",
                "reason": (
                    f"Direct edit to '{rel}' is blocked by harness policy. "
                    "Use the deterministic CLI instead: "
                    "`npm run task:claim -- <id>` (on master), "
                    "`npm run task:submit -- <id> --summary \"...\" --sources \"...\"` (on task/<id>), "
                    "or `npm run task:block -- <id> --blocker \"...\"` (on task/<id>)."
                ),
            }
        if SCRIPT_EXT_RE.search(low) and not cfg.is_deliverable_path(rel):
            deliverables = ", ".join(f"`{d}`" for d in cfg.deliverable_dirs) or "`src/`"
            return {
                "decision": "block",
                "reason": (
                    f"Creating or editing helper script '{rel}' outside {deliverables} is blocked by harness policy. "
                    "Do not write throwaway scripts to work around task/hook rules; use `task:submit` or `task:block`."
                ),
            }
        if subtask_fence and _is_within_root(raw_path, root=root):
            return {
                "decision": "block",
                "reason": (
                    f"{subtask_fence} Direct file edits are disabled until the task handoff is resolved. "
                    "Read, diff, and run tests while planning; use the stated task CLI command to continue."
                ),
            }
        if hc.is_integration_branch(active_branch) and any(low.startswith(pref) for pref in cfg.master_protected_prefixes):
            protected_list = ", ".join(f"`{d}`" for d in cfg.master_protected_prefixes)
            return {
                "decision": "block",
                "reason": (
                    f"Direct edit to '{rel}' on integration branch '{active_branch}' is blocked by harness policy. "
                    f"Claim the READY task first via `task:claim -- <task-id>` "
                    f"(which switches to `task/<task-id>`) before editing {protected_list}."
                ),
            }
        return None

    if tool_name in ("run_shell_command", "Bash", "Shell"):
        cmd = str(tool_input.get("command") or "")
        cmd_no_2to1 = _strip_benign_stderr_redirect(cmd)
        # Security/tamper checks run FIRST so command chaining cannot bypass them via `npm run task:*`
        if SHELL_HOOK_TAMPER_RE.search(cmd) and not SHELL_READONLY_HOOKS_PATH_RE.match(cmd_no_2to1):
            return {
                "decision": "block",
                "reason": (
                    "Modifying, disabling, or renaming git hooks (`scripts/githooks/*`, `core.hooksPath`, `hooks:off`) "
                    "is strictly forbidden. Fix the underlying failure or stop and report it to the user."
                ),
            }
        if SHELL_OPERATOR_CLI_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Reviewer/operator-only CLI commands (`task:accept`, `task:requeue`, `deploy:org`) "
                    "are strictly blocked for local developer workers. "
                    "Use only `npm run task:status|claim|submit|block`."
                ),
            }
        if os.environ.get("HARNESS_SINGLE_TASK", "").strip() == "1" and SHELL_CLAIM_CLI_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "SINGLE_TASK_DISPATCH: This worker session is managed by Project Dispatcher for a single "
                    "assigned task. Do NOT claim another task; finish your concise summary and end the turn "
                    "with `[END_TURN]` so Project Dispatcher can launch a fresh clean-context worker."
                ),
            }
        if SHELL_SUBTASK_TOKEN_RE.search(cmd):
            if not SHELL_SUBTASK_CLI_RE.match(cmd_no_2to1) or any(sep in cmd_no_2to1 for sep in (";", "&&", "||", "|", "&", ">", "<", "$", "`", "\n", "\r")):
                return {
                    "decision": "block",
                    "reason": (
                        "Child-task commands must be a single direct invocation from the repository root. "
                        "OK: `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json`; "
                        "WRONG: `cd <repo> && npm run task:subtask-plan` or chaining with `&&`, `;`, `|`."
                    ),
                }
        cmd_out_unquoted = _strip_quoted_strings(cmd_no_2to1)
        if (
            SHELL_TOOL_OUT_PATH_RE.search(cmd)
            and (not OUT_VIEW_CLI_RE.match(cmd_no_2to1) or SUBTASK_FENCE_SHELL_OPERATOR_RE.search(cmd_out_unquoted))
        ) or (OUT_VIEW_CLI_RE.match(cmd_no_2to1) and SUBTASK_FENCE_SHELL_OPERATOR_RE.search(cmd_out_unquoted)):
            return {
                "decision": "block",
                "reason": (
                    "Direct shell access to `.tool-out/` or piping/chaining `npm run out` is blocked to keep context bounded. "
                    "OK: `npm run out -- errors latest` (run ONE subcommand per call: find, sections, errors, head, tail, slice, grep, stats; hard max 40 lines); "
                    "WRONG: piping/chaining multiple subcommands with `|`, `&&`, `;` or reading `.tool-out/` directly."
                ),
            }
        if subtask_fence and SHELL_PARENT_SUBMIT_RE.match(cmd):
            return {
                "decision": "block",
                "reason": (
                    f"{subtask_fence} Do not submit the root or switch to another task. Finish the planner first, "
                    "then process every work child sequentially with `npm run task:subtask-next` → implement the printed "
                    "leaf → `npm run task:subtask-done -- <subtask-id>`. Submit the root only after no open descendants remain."
                ),
            }
        if subtask_fence and not _subtask_fence_allows_shell(cmd, subtask_fence):
            return {
                "decision": "block",
                "reason": (
                    f"{subtask_fence} Shell is read-only while this fence is active; only direct recovery "
                    "subtask CLI, read-only inspection, and known test/validation commands are allowed."
                ),
            }
        if SHELL_GIT_PUSH_RE.search(cmd):
            return {
                "decision": "block",
                "reason": "Direct `git push` is blocked by workbench policy (requires explicit user approval).",
            }
        if SHELL_GIT_NO_VERIFY_RE.search(cmd):
            return {
                "decision": "block",
                "reason": "`git commit --no-verify` is strictly forbidden by harness policy.",
            }
        if SHELL_GIT_AMEND_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "`git commit --amend` is blocked by harness policy (a failed pre-commit creates no commit). "
                    "Use `npm run task:submit` or `npm run task:block`."
                ),
            }
        if SHELL_GIT_FORCE_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Force-moving/deleting branches (`git branch -f/-D`) or `git reset --hard` is blocked by harness policy. "
                    "Use `npm run task:claim|submit|block` or stop and report the issue to the user."
                ),
            }
        if SHELL_GIT_BRANCH_OR_MERGE_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Manual `git merge`, `git rebase`, `git cherry-pick`, and raw branch creation/deletion "
                    "(`git checkout -b`, `git switch -c`, `git branch -d/-D/-f/-m`) are blocked for local workers. "
                    "Always create feature branches via `npm run task:claim -- <id>` and let the reviewer merge via `task:accept`."
                ),
            }
        if SHELL_FILE_MUTATE_PROTECTED_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Shell file operations (`move`/`rm`/`del`/`ren`/`cp`) targeting protected workbench paths "
                    "(`tasks/`, `ops/`, `worker/`, `scripts/`, root toolchain configs) are blocked."
                ),
            }
        if SHELL_TEMP_SCRIPT_RE.search(cmd):
            return {
                "decision": "block",
                "reason": "Running throwaway helper scripts (`_*.py`) is blocked by harness policy.",
            }
        if SHELL_TASK_CLI_RE.search(cmd) and not any(sep in cmd for sep in (";", "&&", "||")):
            return None
        if SHELL_TASK_CLI_RE.search(cmd) and not SHELL_GIT_COMMIT_RE.search(cmd) and not SHELL_REDIRECT_OPS_RE.search(cmd) and not SHELL_INLINE_MUTATE_RE.search(cmd):
            return None
        if SHELL_GIT_COMMIT_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Direct `git commit` is blocked for local agents. "
                    "Use `npm run task:submit -- <id> --summary \"...\" --sources \"...\"` "
                    "or `npm run task:block -- <id> --blocker \"...\"` on `task/<id>`."
                ),
            }
        if SHELL_GIT_MV_TASKS_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Manual `git mv tasks/...` is blocked. Use `npm run task:claim -- <id>` on master "
                    "(or `npm run task:accept` / `npm run task:requeue` as reviewer)."
                ),
            }
        if SHELL_INLINE_MUTATE_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Inline interpreter commands modifying protected workbench paths (`tasks/`, `ops/`, `worker/`, "
                    "`allowed_test_edits`, `Completion Record`, `.gitleaks`) are blocked. Use `npm run task:*`."
                ),
            }
        if SHELL_REDIRECT_OPS_RE.search(cmd):
            return {
                "decision": "block",
                "reason": (
                    "Direct shell writes to task records or global ops dashboards are blocked. "
                    "Use `npm run task:claim|submit|block` instead."
                ),
            }

    return None


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0
    decision = check_pre_tool_use(payload)
    if decision:
        print(json.dumps(decision, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
