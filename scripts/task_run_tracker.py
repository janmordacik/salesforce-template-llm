#!/usr/bin/env python3
"""Unfinished-run tracker and blocked-task planning metrics collector (Python 3 stdlib only).

Tracks consecutive unfinished runs (circuit-breaker or compaction halts) per `task/<id>`
branch in `.supervisor/ledger/task-runs.json` so the harness hard-stops and escalates to
the reviewer after MAX_UNFINISHED_RUNS (default 2).

Records structured size, complexity, and failure-class metrics for every blocked task into
`.supervisor/ledger/blocked-task-metrics.jsonl` to inform future task decomposition and
sizing limits for Qwen.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import tool_ledger as tl  # noqa: E402

MAX_UNFINISHED_RUNS = 2
TASK_RUNS_FILENAME = "task-runs.json"
BLOCKED_METRICS_FILENAME = "blocked-task-metrics.jsonl"

TASK_ID_RE = re.compile(r"\b(\d{14}(?:-\d{2})?)\b")
FAMILY_TASK_FILENAME_RE = re.compile(r"^(\d{14})(?:-(\d{2}))?-(?:bugfix|feature|improvement|research)-")
TEST_FILE_RE = re.compile(
    r"(?:Test\.cls$|__tests__/.*\.(?:test|spec)\.[jt]sx?$|\.(?:test|spec)\.[jt]sx?$|(?:^|/)test/test_.*\.py$)",
    re.IGNORECASE,
)

INFRA_ERROR_RE = re.compile(
    r"(?:ETIMEDOUT|ECONNREFUSED|ECONNRESET|ENOTFOUND|EAI_AGAIN|socket\s+hang\s+up|"
    r"502\b|503\b|504\b|429\b|too\s+many\s+requests|service\s+unavailable|rate[- ]limit|"
    r"timed?\s*out|network\s+error|connection\s+(?:refused|reset|failed|closed)|"
    r"expired\s+access/refresh\s+token|refresh\s+token|auth(?:entication)?\s+(?:failed|expired)|"
    r"unable\s+to\s+reach|devorg.*unavailable)",
    re.IGNORECASE,
)
TOOL_USAGE_ERROR_RE = re.compile(
    r"(?:\[task-cli\s+ERROR\]|FROZEN_TEST_|MISSING_SESSION_EVIDENCE|UNRESOLVED_IDE_CHECK|"
    r"FABRICATED_TOKEN|TOKEN_STATUS_MISMATCH|TOOL_EVIDENCE_MISMATCH|blocked\s+by\s+harness\s+policy|"
    r"unrecognized\s+arguments|the\s+following\s+arguments\s+are\s+required|"
    r"--traceability\s+is\s+required|--traceability\s+has\s+only|"
    r"old_string\s+not\s+found|not\s+recognized\s+as\s+the\s+name\s+of\s+a\s+cmdlet|"
    r"command\s+not\s+found|gitleaks|leaks?\s+found|pre-commit.*failed)",
    re.IGNORECASE,
)
IMPL_CMD_OR_ERROR_RE = re.compile(
    r"(?:npm\s+run\s+(?:verify|validate|lint|test|typecheck|analyze:apex|validate:apex|test:apex|validate:org|validate:contracts|validate:sfdx)|"
    r"npm\s+test|renmy|sfdx-lwc-jest|eslint|tsc\b|code-analyzer|pmd\b|"
    r"System\.\w+Exception|AssertException|NullPointerException|Compile\s+fail|Test\s+Failures|"
    r"AssertionError|FAIL\s+src/|error\s+TS\d+|Method\s+does\s+not\s+exist|Variable\s+does\s+not\s+exist|"
    r"Unexpected\s+token|CognitiveComplexity|CyclomaticComplexity|ExcessiveParameterList)",
    re.IGNORECASE,
)


def max_unfinished_runs() -> int:
    """The stop threshold is fixed: operators cannot silently raise it above two."""
    return MAX_UNFINISHED_RUNS


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def task_runs_path(ledger_dir: Path | None = None) -> Path:
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    return base / TASK_RUNS_FILENAME


def blocked_metrics_path(ledger_dir: Path | None = None) -> Path:
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    return base / BLOCKED_METRICS_FILENAME


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_json_dict(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _git_out(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def _changed_paths(root: Path) -> list[str]:
    paths: set[str] = set()
    for git_args in (
        ("diff", "--name-only"),
        ("diff", "--cached", "--name-only"),
        ("ls-files", "--others", "--exclude-standard"),
    ):
        for line in _git_out(root, *git_args).splitlines():
            p = line.strip().replace("\\", "/")
            if p:
                paths.add(p)
    return sorted(paths)


def _count_file_lines(path: Path) -> int:
    try:
        with path.open("rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def compute_wip_metrics(root: Path) -> dict[str, Any]:
    """Compute deterministic WIP size & diff fingerprint metrics for src/, stubs/, and docs/."""
    dirty = _changed_paths(root)
    src_paths = [p for p in dirty if p.startswith("src/") or p.startswith("stubs/")]
    doc_paths = [p for p in dirty if p.startswith("docs/")]
    test_paths = [p for p in src_paths if TEST_FILE_RE.search(p)]
    prod_paths = [p for p in src_paths if p not in test_paths]

    # Line deltas for tracked files via `git diff --numstat HEAD -- src/ stubs/`
    tracked_added = 0
    tracked_deleted = 0
    tracked_seen: set[str] = set()
    for line in _git_out(root, "diff", "--numstat", "HEAD", "--", "src/", "stubs/").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_s, del_s, rel = parts[0], parts[1], parts[2].strip().replace("\\", "/")
        tracked_seen.add(rel)
        if add_s.isdigit():
            tracked_added += int(add_s)
        if del_s.isdigit():
            tracked_deleted += int(del_s)

    # Untracked new files under src/ and stubs/ count all lines as added
    untracked_added = 0
    for rel in src_paths:
        if rel not in tracked_seen:
            full = root / rel
            if full.is_file():
                untracked_added += _count_file_lines(full)

    # Largest touched file under src/ or stubs/ + deterministic WIP content hash
    max_file_lines = 0
    hasher = hashlib.sha256()
    for rel in sorted(src_paths):
        full = root / rel
        if full.is_file():
            raw = full.read_bytes()
            max_file_lines = max(max_file_lines, raw.count(b"\n") + (0 if raw.endswith(b"\n") or not raw else 1))
            hasher.update(f"F:{rel}:".encode("utf-8"))
            hasher.update(hashlib.sha256(raw).hexdigest().encode("ascii"))
            hasher.update(b"\n")
        else:
            hasher.update(f"D:{rel}\n".encode("utf-8"))

    lines_added = tracked_added + untracked_added
    lines_deleted = tracked_deleted
    return {
        "wip_src_files": len(src_paths),
        "wip_prod_files": len(prod_paths),
        "wip_test_files": len(test_paths),
        "wip_doc_files": len(doc_paths),
        "wip_lines_added": lines_added,
        "wip_lines_deleted": lines_deleted,
        "wip_total_lines": lines_added + lines_deleted,
        "wip_max_file_lines": max_file_lines,
        "wip_diff_hash": hasher.hexdigest()[:16] if src_paths else "empty",
    }


def classify_failure(target: str, error_text: str) -> str:
    """Classify a failed tool entry into implementation, infrastructure, tool_usage, or unknown."""
    combined = f"{target or ''}\n{error_text or ''}"
    if INFRA_ERROR_RE.search(combined):
        return "infrastructure"
    if TOOL_USAGE_ERROR_RE.search(combined):
        return "tool_usage"
    if IMPL_CMD_OR_ERROR_RE.search(combined):
        return "implementation"
    return "unknown"


def summarize_session_friction(ledger_dir: Path | None, session_id: str | None = None) -> dict[str, Any]:
    """Summarize failure counts and dominant failure class from the target or latest session ledger."""
    if session_id:
        entries = tl.load_session_entries(session_id, ledger_dir=ledger_dir)
    else:
        _sid, entries = tl.load_latest_session(ledger_dir=ledger_dir, max_age_minutes=180)

    breakdown = {"implementation": 0, "infrastructure": 0, "tool_usage": 0, "unknown": 0}
    shell_failures = 0
    verify_failures = 0
    ide_check_failures = 0
    edit_count = 0
    failure_count = 0
    failed_entries: list[str] = []

    for entry in entries:
        cat = str(entry.get("category") or "")
        status = str(entry.get("status") or "").upper()
        target = str(entry.get("target") or "")
        err = str(entry.get("error") or "")
        if status == "FAIL":
            failure_count += 1
            normalized_error = re.sub(r"\s+", " ", err).strip().lower()
            if normalized_error:
                failed_entries.append(normalized_error[:2000])

        if cat == "edit" and status in ("OK", "PASS"):
            edit_count += 1
        elif cat == "ide_check" and status == "FAIL":
            ide_check_failures += 1
            breakdown["implementation"] += 1
        elif cat == "shell" and status == "FAIL":
            shell_failures += 1
            if re.search(r"\b(?:verify|validate|lint|test|analyze:apex|renmy|jest|tsc)\b", target, re.IGNORECASE):
                verify_failures += 1
            cls = classify_failure(target, err)
            breakdown[cls] += 1
        elif status == "FAIL":
            cls = classify_failure(target, err)
            breakdown[cls] += 1

    dominant = "unknown"
    best = 0
    for key in ("implementation", "infrastructure", "tool_usage", "unknown"):
        if breakdown[key] > best:
            best = breakdown[key]
            dominant = key

    error_signature = ""
    if failed_entries:
        signature_source = max(set(failed_entries), key=failed_entries.count)
        error_signature = hashlib.sha256(signature_source.encode("utf-8")).hexdigest()[:16]

    return {
        "shell_failures": shell_failures,
        "verify_failures": verify_failures,
        "ide_check_failures": ide_check_failures,
        "failure_count": failure_count,
        "error_signature": error_signature,
        "edit_count": edit_count,
        "failure_breakdown": breakdown,
        "dominant_failure_class": dominant,
    }


def _parse_int_header(header: str, key: str) -> int | None:
    m = re.search(rf"^- {re.escape(key)}:\s*(\d+)\b", header, re.MULTILINE)
    return int(m.group(1)) if m else None


def _parse_str_header(header: str, key: str) -> str:
    m = re.search(rf"^- {re.escape(key)}:\s*(.+?)\s*$", header, re.MULTILINE)
    return m.group(1).strip() if m else ""


def _count_section_items(text: str, heading: str, item_re: re.Pattern[str]) -> int:
    m = re.search(rf"^##\s+{re.escape(heading)}\b.*$", text, re.MULTILINE)
    if not m:
        return 0
    rest = text[m.end():]
    nxt = re.search(r"^##\s+", rest, re.MULTILINE)
    block = rest[: nxt.start()] if nxt else rest
    return len(item_re.findall(block))


def parse_task_spec_metrics(task_text: str) -> dict[str, Any]:
    """Extract deterministic planned size & complexity signals from a task markdown spec."""
    parts = re.split(r"^##\s", task_text, maxsplit=1, flags=re.MULTILINE)
    header = parts[0]
    body = "## " + parts[1] if len(parts) > 1 else ""

    deps_raw = _parse_str_header(header, "depends_on")
    deps = TASK_ID_RE.findall(deps_raw) if deps_raw else []

    scope_count = _count_section_items(task_text, "Scope", re.compile(r"^\s*\d+\.\s+\S", re.MULTILINE))
    ac_count = _count_section_items(
        task_text,
        "Acceptance Criteria",
        re.compile(r"^\s*-\s*\[[ xX]\]\s+\S", re.MULTILINE),
    )

    return {
        "task_type": _parse_str_header(header, "type") or "unknown",
        "estimated_code_lines": _parse_int_header(header, "estimated_code_lines"),
        "estimated_text_lines": _parse_int_header(header, "estimated_text_lines"),
        "estimated_total_lines": _parse_int_header(header, "estimated_total_lines"),
        "scope_item_count": scope_count,
        "acceptance_criteria_count": ac_count,
        "depends_on_count": len(deps),
        "spec_chars": len(body.strip()),
    }


def _branch_compaction_count(branch: str, ledger_dir: Path | None) -> int:
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    counts = _load_json_dict(base / "task-compactions.json")
    try:
        return int(counts.get(branch) or 0)
    except (TypeError, ValueError):
        return 0


def record_unfinished_run(
    *,
    task_id: str,
    branch: str,
    session_id: str,
    reason: str,
    detail: str = "",
    run_key: str | None = None,
    root: Path | None = None,
    ledger_dir: Path | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Idempotently record an unfinished run for `task_id` and return updated streak state."""
    path = task_runs_path(ledger_dir)
    store = _load_json_dict(path)
    entry = store.get(task_id)
    if not isinstance(entry, dict):
        entry = {
            "task_id": task_id,
            "branch": branch,
            "consecutive_unfinished": 0,
            "runs": [],
            "auto_blocked_at": None,
        }

    runs = entry.get("runs")
    if not isinstance(runs, list):
        runs = []

    effective_key = run_key or f"{session_id}:{reason}"
    already_recorded = any(isinstance(r, dict) and r.get("run_key") == effective_key for r in runs)

    if not already_recorded:
        wip = compute_wip_metrics(root) if root is not None else {}
        friction = summarize_session_friction(ledger_dir, session_id=session_id)
        runs.append(
            {
                "run_key": effective_key,
                "session_id": str(session_id or ""),
                "reason": reason,
                "detail": (detail or "")[:240],
                "ts": utc_now_iso(),
                "wip_diff_hash": wip.get("wip_diff_hash", ""),
                "wip_total_lines": wip.get("wip_total_lines", 0),
                "dominant_failure_class": friction["dominant_failure_class"],
                "failure_count": friction["failure_count"],
                "error_signature": friction["error_signature"],
                "failure_breakdown": friction["failure_breakdown"],
            }
        )
        entry["runs"] = runs
        entry["branch"] = branch
        entry["consecutive_unfinished"] = len(runs)
        store[task_id] = entry
        _save_json_dict(path, store)

    max_runs = max_unfinished_runs() if limit is None else min(max_unfinished_runs(), max(1, int(limit)))
    count = int(entry.get("consecutive_unfinished") or len(runs))
    reasons = [str(r.get("reason") or "unknown") for r in runs if isinstance(r, dict)]
    return {
        "task_id": task_id,
        "branch": branch,
        "count": count,
        "limit": max_runs,
        "should_auto_block": count >= max_runs,
        "already_recorded": already_recorded,
        "already_auto_blocked": bool(entry.get("auto_blocked_at")),
        "reasons": reasons,
        "runs": runs,
    }


def mark_task_auto_blocked(
    task_id: str,
    *,
    ledger_dir: Path | None = None,
    reason: str = "REPEATED_UNFINISHED_RUNS",
) -> None:
    """Persist a fail-closed task lock with its specific reviewer escalation reason."""
    path = task_runs_path(ledger_dir)
    store = _load_json_dict(path)
    entry = store.get(task_id)
    if not isinstance(entry, dict):
        entry = {"task_id": task_id, "branch": f"task/{task_id}", "runs": [], "consecutive_unfinished": 0}
    if not entry.get("auto_blocked_at"):
        entry["auto_blocked_at"] = utc_now_iso()
    entry["escalation_reason"] = reason
    entry["escalation_role"] = "reviewer"
    store[task_id] = entry
    _save_json_dict(path, store)


def get_task_run_state(task_id: str, *, ledger_dir: Path | None = None) -> dict[str, Any]:
    store = _load_json_dict(task_runs_path(ledger_dir))
    entry = store.get(task_id)
    return entry if isinstance(entry, dict) else {}


def is_task_auto_blocked(task_id: str, *, ledger_dir: Path | None = None) -> bool:
    return bool(get_task_run_state(task_id, ledger_dir=ledger_dir).get("auto_blocked_at"))


def collect_subtask_tree_metrics(root: Path, root_id: str) -> dict[str, int]:
    """Summarize durable child task records for a blocked root task."""
    children: dict[str, str] = {}
    states: dict[str, str] = {}
    kinds: dict[str, str] = {}
    for queue in ("todo", "active", "done"):
        qdir = root / "tasks" / queue
        if not qdir.is_dir():
            continue
        for path in qdir.glob("*.md"):
            match = FAMILY_TASK_FILENAME_RE.match(path.name)
            if not match or match.group(1) != root_id or not match.group(2):
                continue
            child_id = f"{root_id}-{match.group(2)}"
            text = path.read_text(encoding="utf-8", errors="replace")
            header = re.split(r"^##\s", text, maxsplit=1, flags=re.MULTILINE)[0]
            parent_match = re.search(r"^- parent:\s*(\S+)\s*$", header, re.MULTILINE)
            state_match = re.search(r"^- state:\s*(\S+)\s*$", header, re.MULTILINE)
            kind_match = re.search(r"^- subtask_kind:\s*(\S+)\s*$", header, re.MULTILINE)
            if parent_match:
                children[child_id] = parent_match.group(1)
            states[child_id] = state_match.group(1) if state_match else "UNKNOWN"
            kinds[child_id] = kind_match.group(1) if kind_match else "planned"

    depths: dict[str, int] = {}
    for child_id in children:
        depth = 1
        parent = children[child_id]
        seen = {child_id}
        while parent != root_id and parent in children and parent not in seen:
            seen.add(parent)
            depth += 1
            parent = children[parent]
        depths[child_id] = depth

    terminal = {"SUBTASK_DONE", "PENDING_CHANGE", "DONE"}
    return {
        "subtask_count": len(children),
        "subtask_completed_count": sum(1 for state in states.values() if state in terminal),
        "subtask_open_count": sum(1 for state in states.values() if state not in terminal),
        "subtask_repair_count": sum(1 for kind in kinds.values() if kind == "repair"),
        "subtask_max_depth": max(depths.values(), default=0),
    }


def reset_task_runs(task_id: str, *, ledger_dir: Path | None = None) -> None:
    """Clear consecutive unfinished-run streak when a task is submitted, accepted, or requeued."""
    path = task_runs_path(ledger_dir)
    if not path.is_file():
        return
    store = _load_json_dict(path)
    if task_id in store:
        del store[task_id]
        _save_json_dict(path, store)


def collect_blocked_task_metrics(
    *,
    root: Path,
    task_id: str,
    task_rel: str,
    task_text: str,
    blocker: str,
    trigger: str = "manual_block",
    ledger_dir: Path | None = None,
    session_id: str | None = None,
    auto_block_committed: bool = True,
    auto_block_error: str = "",
) -> dict[str, Any]:
    """Collect a full planning-metrics snapshot for a blocked task."""
    branch = f"task/{task_id}"
    spec = parse_task_spec_metrics(task_text)
    wip = compute_wip_metrics(root)
    friction = summarize_session_friction(ledger_dir, session_id=session_id)
    run_state = get_task_run_state(task_id, ledger_dir=ledger_dir)
    runs = run_state.get("runs") if isinstance(run_state.get("runs"), list) else []
    run_reasons = [str(r.get("reason") or "unknown") for r in runs if isinstance(r, dict)]
    distinct_sessions = sorted({str(r.get("session_id") or "") for r in runs if isinstance(r, dict) and r.get("session_id")})

    return {
        "schema_version": 1,
        "recorded_at": utc_now_iso(),
        "task_id": task_id,
        "task_file": task_rel,
        "trigger": trigger,
        "blocker_reason": (blocker or "").strip()[:300],
        "auto_block_committed": auto_block_committed,
        "auto_block_error": (auto_block_error or "")[:240],
        **spec,
        **wip,
        "unfinished_runs": int(run_state.get("consecutive_unfinished") or len(runs)),
        "run_reasons": run_reasons,
        "session_count": len(distinct_sessions),
        "compaction_count": _branch_compaction_count(branch, ledger_dir),
        **collect_subtask_tree_metrics(root, task_id),
        **friction,
    }


def append_blocked_task_metrics(record: dict[str, Any], *, ledger_dir: Path | None = None) -> Path:
    path = blocked_metrics_path(ledger_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    event_key = str(record.get("event_key") or "")
    if event_key and any(str(row.get("event_key") or "") == event_key for row in load_blocked_task_metrics(ledger_dir)):
        return path
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def load_blocked_task_metrics(ledger_dir: Path | None = None) -> list[dict[str, Any]]:
    path = blocked_metrics_path(ledger_dir)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def format_block_metrics_markdown(record: dict[str, Any]) -> str:
    """Format a compact, gitleaks-clean `## Block Metrics` section for reviewer visibility."""
    est_total = record.get("estimated_total_lines")
    est_str = str(est_total) if est_total is not None else "n/a"
    reasons = ", ".join(record.get("run_reasons") or []) or "none"
    lines = [
        "",
        "## Block Metrics",
        "",
        f"- recorded_at: {record.get('recorded_at', '')}",
        f"- trigger: {record.get('trigger', 'manual_block')}",
        f"- unfinished_runs: {record.get('unfinished_runs', 0)} (reasons: {reasons})",
        f"- compactions: {record.get('compaction_count', 0)}",
        f"- subtasks: total={record.get('subtask_count', 0)}, completed={record.get('subtask_completed_count', 0)}, open={record.get('subtask_open_count', 0)}, repairs={record.get('subtask_repair_count', 0)}, max_depth={record.get('subtask_max_depth', 0)}",
        f"- planned_size: estimated_total_lines={est_str}, scope_items={record.get('scope_item_count', 0)}, acceptance_criteria={record.get('acceptance_criteria_count', 0)}, depends_on={record.get('depends_on_count', 0)}",
        f"- wip_size: src_files={record.get('wip_src_files', 0)} (prod={record.get('wip_prod_files', 0)}, test={record.get('wip_test_files', 0)}), total_lines={record.get('wip_total_lines', 0)} (+{record.get('wip_lines_added', 0)}/-{record.get('wip_lines_deleted', 0)}), max_file_lines={record.get('wip_max_file_lines', 0)}",
        f"- failures: count={record.get('failure_count', 0)}, dominant_class={record.get('dominant_failure_class', 'unknown')}, error_signature={record.get('error_signature', '')}, shell_failures={record.get('shell_failures', 0)}, verify_failures={record.get('verify_failures', 0)}, ide_check_failures={record.get('ide_check_failures', 0)}",
    ]
    return "\n".join(lines) + "\n"


def _round_down_10(value: float, floor: int = 80) -> int:
    return max(floor, int(value // 10) * 10)


def summarize_planning_insights(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate blocked-task metrics into planning statistics and suggested caps for Qwen."""
    if not records:
        return {"count": 0, "distinct_tasks": 0, "by_trigger": {}, "by_failure_class": {}, "stats": {}, "recommendations": []}

    by_trigger: dict[str, int] = {}
    by_class: dict[str, int] = {}
    est_lines: list[int] = []
    scope_counts: list[int] = []
    wip_lines: list[int] = []
    wip_files: list[int] = []
    max_files: list[int] = []
    compactions: list[int] = []
    subtask_counts: list[int] = []
    subtask_repairs: list[int] = []
    subtask_depths: list[int] = []
    distinct_tasks: set[str] = set()

    for rec in records:
        tid = str(rec.get("task_id") or "")
        if tid:
            distinct_tasks.add(tid)
        trig = str(rec.get("trigger") or "manual_block")
        by_trigger[trig] = by_trigger.get(trig, 0) + 1
        cls = str(rec.get("dominant_failure_class") or "unknown")
        by_class[cls] = by_class.get(cls, 0) + 1

        if isinstance(rec.get("estimated_total_lines"), int):
            est_lines.append(rec["estimated_total_lines"])
        if isinstance(rec.get("scope_item_count"), int) and rec["scope_item_count"] > 0:
            scope_counts.append(rec["scope_item_count"])
        if isinstance(rec.get("wip_total_lines"), int):
            wip_lines.append(rec["wip_total_lines"])
        if isinstance(rec.get("wip_src_files"), int):
            wip_files.append(rec["wip_src_files"])
        if isinstance(rec.get("wip_max_file_lines"), int) and rec["wip_max_file_lines"] > 0:
            max_files.append(rec["wip_max_file_lines"])
        if isinstance(rec.get("compaction_count"), int):
            compactions.append(rec["compaction_count"])
        if isinstance(rec.get("subtask_count"), int):
            subtask_counts.append(rec["subtask_count"])
        if isinstance(rec.get("subtask_repair_count"), int):
            subtask_repairs.append(rec["subtask_repair_count"])
        if isinstance(rec.get("subtask_max_depth"), int):
            subtask_depths.append(rec["subtask_max_depth"])

    def _agg(vals: list[int]) -> dict[str, float | int] | None:
        if not vals:
            return None
        return {
            "n": len(vals),
            "min": min(vals),
            "median": round(statistics.median(vals), 1),
            "max": max(vals),
        }

    stats = {
        "estimated_total_lines": _agg(est_lines),
        "scope_item_count": _agg(scope_counts),
        "wip_total_lines": _agg(wip_lines),
        "wip_src_files": _agg(wip_files),
        "wip_max_file_lines": _agg(max_files),
        "compaction_count": _agg(compactions),
        "subtask_count": _agg(subtask_counts),
        "subtask_repair_count": _agg(subtask_repairs),
        "subtask_max_depth": _agg(subtask_depths),
    }

    recommendations: list[str] = []
    if est_lines:
        med_est = statistics.median(est_lines)
        suggested_est = _round_down_10(med_est * 0.75, floor=80)
        recommendations.append(
            f"Lower max estimated_total_lines to <= {suggested_est} (blocked median={med_est:.0f}, n={len(est_lines)})."
        )
    if scope_counts:
        med_scope = statistics.median(scope_counts)
        suggested_scope = max(2, int(med_scope) - 1)
        recommendations.append(
            f"Keep Scope items <= {suggested_scope} per task (blocked median={med_scope:.1f}, n={len(scope_counts)})."
        )
    if wip_files:
        med_files = statistics.median(wip_files)
        if med_files >= 3:
            recommendations.append(
                f"Split tasks touching > {max(2, int(med_files) - 1)} src/ files (blocked median={med_files:.1f}, n={len(wip_files)})."
            )
    if max_files:
        med_max = statistics.median(max_files)
        suggested_file = _round_down_10(med_max * 0.8, floor=100)
        recommendations.append(
            f"Keep largest single src/ file <= {suggested_file} lines (blocked median={med_max:.0f}, n={len(max_files)})."
        )

    return {
        "count": len(records),
        "distinct_tasks": len(distinct_tasks),
        "by_trigger": by_trigger,
        "by_failure_class": by_class,
        "stats": stats,
        "recommendations": recommendations,
    }
