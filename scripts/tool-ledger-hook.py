#!/usr/bin/env python3
"""Qwen Code hook entrypoint for the Tool Evidence Ledger.

Handles:
  - --event post    (PostToolUse): records evidence-bearing tools & returns [LEDGER EV-...] receipt
  - --event failure (PostToolUseFailure): records failed tool calls & warns against reporting PASS
  - --event stop    (Stop): blocks premature/fabricated completion claims against the session ledger
"""

from __future__ import annotations

import argparse
import fnmatch
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import tool_ledger as tl  # noqa: E402

POSITIVE_STATUS_RE = re.compile(
    r"\b(?:pass(?:ed)?|exit(?:\s+code)?\s*[:=]?\s*0|succeeded|success|green|clean|0\s+errors?)\b",
    re.IGNORECASE,
)
NEGATION_RE = re.compile(
    r"\b(?:not\s+run|not_run|did\s+not\s+run|never\s+ran|failed|fail|error|blocked|unable|skipped|cannot)\b",
    re.IGNORECASE,
)

MCP_CLAIM_RE = re.compile(
    r"(?:verified\s+(?:against|via|using|with)\s+[^\n.]{0,80}(?:mcp__|context7|exa)"
    r"|via\s+`?mcp__[a-z0-9_-]+"
    r"|(?:context7|exa)\s+(?:returned|confirmed|verified)"
    r"|queried\s+`?mcp__[a-z0-9_-]+)",
    re.IGNORECASE,
)

VERIFY_CLAIM_RE = re.compile(
    r"(?:npm\s+run\s+verify[^\n]{0,80}(?:exit(?:\s+code)?\s*[:=]?\s*0|pass(?:ed)?|green|all\s+(?:8|eight)\s+sub-?gates)"
    r"|(?:exit(?:\s+code)?\s*[:=]?\s*0|pass(?:ed)?)[^\n]{0,60}npm\s+run\s+verify)",
    re.IGNORECASE,
)

FIRST_PERSON_RUN_RE = re.compile(
    r"\b(?:i\s+(?:ran|executed|verified)|ran\s+`?npm\s+run\s+verify|executed\s+`?npm\s+run\s+verify"
    r"|live\s+run\s+of\s+`?npm\s+run\s+verify|exit\s+code\s*:\s*0)\b",
    re.IGNORECASE,
)

END_TURN_MARKER = "[END_TURN]"
END_TURN_LINE_RE = re.compile(r"^\s*(?:[`*_]{0,2})\[END_TURN\](?:[`*_]{0,2})\s*$")
TASK_FILENAME_RE = re.compile(r"^(?P<root>\d{14})(?:-(?P<sequence>\d{2}))?-(?:bugfix|feature|improvement|research)-")
TASK_BRANCH_RE = re.compile(r"^task/(?P<root>\d{14})$")


def has_end_turn_marker(text: str) -> bool:
    """Return True iff the last non-empty line is the explicit [END_TURN] marker."""
    if not text:
        return False
    for line in reversed(text.splitlines()):
        if line.strip():
            return bool(END_TURN_LINE_RE.match(line))
    return False


def _task_record(path: Path) -> tuple[str, str, str] | None:
    """Return (id, state, parent) for a task filename/header, when recognized."""
    match = TASK_FILENAME_RE.match(path.name)
    if not match:
        return None
    task_id = match.group("root")
    if match.group("sequence"):
        task_id += f"-{match.group('sequence')}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    header = re.split(r"^##\s", text, maxsplit=1, flags=re.MULTILINE)[0]
    state_match = re.search(r"^- state:\s*(\S+)\s*$", header, re.MULTILINE)
    parent_match = re.search(r"^- parent:\s*(\S+)\s*$", header, re.MULTILINE)
    return task_id, state_match.group(1) if state_match else "", parent_match.group(1) if parent_match else ""


def _select_active_task_file(root: Path, branch: str) -> tuple[Path | None, str | None]:
    """Inject the active child leaf on a task branch; otherwise inject its exact root."""
    active_dir = root / "tasks" / "active"
    if not active_dir.is_dir():
        return None, None
    records: dict[str, tuple[Path, str, str]] = {}
    duplicates: set[str] = set()
    for queue in ("todo", "active", "done"):
        queue_dir = root / "tasks" / queue
        if not queue_dir.is_dir():
            continue
        for path in queue_dir.glob("*.md"):
            record = _task_record(path)
            if record:
                task_id, state, parent = record
                if task_id in records:
                    duplicates.add(task_id)
                records[task_id] = (path, state, parent)

    branch_match = TASK_BRANCH_RE.fullmatch(branch)
    if branch_match:
        root_id = branch_match.group("root")
        root_record = records.get(root_id)
        root_file = root_record[0] if root_record and root_record[0].parent == active_dir else None
        family_duplicates = sorted(task_id for task_id in duplicates if task_id == root_id or task_id.startswith(root_id + "-"))
        if family_duplicates:
            return root_file, f"DUPLICATE_TASK_ID: resolve duplicate task record(s) before resuming: {', '.join(family_duplicates)}."
        child_ids = {
            task_id for task_id, (_path, _state, parent) in records.items()
            if task_id.startswith(root_id + "-") and parent
        }
        parents = {records[task_id][2] for task_id in child_ids}
        active_leaves = [
            records[task_id][0]
            for task_id in child_ids
            if records[task_id][1] == "IN_PROGRESS"
            and records[task_id][0].parent == active_dir
            and task_id not in parents
        ]
        if len(active_leaves) == 1:
            return active_leaves[0], None
        if len(active_leaves) > 1:
            return root_file, "MULTIPLE_ACTIVE_SUBTASK_LEAVES: stop and ask the reviewer to resolve the task family state."
        return root_file, None

    root_active = [
        path for task_id, (path, state, _parent) in records.items()
        if "-" not in task_id and path.parent == active_dir and state in {"READY", "IN_PROGRESS", "BLOCKED"}
    ]
    return (root_active[0], None) if len(root_active) == 1 else (None, None)


def read_stdin_payload(payload_file: str | None = None) -> dict[str, Any]:
    if payload_file:
        raw = Path(payload_file).read_text(encoding="utf-8", errors="replace").strip()
    elif sys.stdin.isatty():
        return {}
    else:
        raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def emit_json(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")


import harness_config as hc  # noqa: E402

_HC = hc.load_harness_config(ROOT)
TEST_FILE_RE = _HC.test_file_re
TEST_CMD_RE = _HC.verify_tracked_cmd_re


def _has_prior_test_failure(entries: list[dict[str, Any]], before_seq: int) -> bool:
    for rec in entries:
        if int(rec.get("seq") or 0) >= before_seq:
            continue
        if rec.get("category") == "shell" and rec.get("status") == "FAIL":
            if TEST_CMD_RE.search(str(rec.get("target") or "")):
                return True
    return False


ALLOWED_TEST_EDITS_RE = re.compile(r"^\s*-\s*allowed_test_edits:\s*(.+?)\s*$", re.MULTILINE)


def _normalize_rel_path(target_path: str, root: Path = ROOT) -> str:
    raw = (target_path or "").strip()
    if not raw:
        return ""
    p = Path(raw)
    try:
        return (
            p.resolve().relative_to(root.resolve()).as_posix()
            if p.is_absolute()
            else raw.replace("\\", "/").lstrip("./")
        )
    except ValueError:
        return ""


def _is_committed_in_head(target_path: str, root: Path = ROOT) -> bool:
    """Return True iff target_path resolves to a file already committed in HEAD."""
    rel = _normalize_rel_path(target_path, root)
    if not rel:
        return False
    try:
        proc = subprocess.run(
            ["git", "cat-file", "-e", f"HEAD:{rel}"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _parse_allowed_test_edits(content: str) -> list[str]:
    if not content:
        return []
    header = re.split(r"^##\s", content, maxsplit=1, flags=re.MULTILINE)[0]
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
        if cleaned and cleaned not in ("*", "**", "**/*"):
            out.append(cleaned)
    return out


def _is_preauthorized_test_edit(target_path: str, root: Path = ROOT) -> bool:
    """Return True iff target_path matches HEAD's pre-authorized allowed_test_edits for the active task."""
    rel = _normalize_rel_path(target_path, root)
    if not rel:
        return False
    try:
        br_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        branch = br_proc.stdout.strip() if br_proc.returncode == 0 else ""
    except Exception:
        branch = ""

    candidate_rels: list[str] = []
    branch_match = TASK_BRANCH_RE.fullmatch(branch)
    if branch_match:
        root_id = branch_match.group("root")
        for queue in ("active", "todo"):
            qdir = root / "tasks" / queue
            if qdir.is_dir():
                for md in sorted(qdir.glob(f"{root_id}*.md")):
                    candidate_rels.append(f"tasks/{queue}/{md.name}")
    else:
        active_file, _err = _select_active_task_file(root, branch)
        if active_file is not None:
            candidate_rels.append(f"tasks/active/{active_file.name}")

    patterns: list[str] = []
    seen_blobs: set[str] = set()
    for cand in candidate_rels:
        name = Path(cand).name
        for head_ref in (cand, f"tasks/active/{name}", f"tasks/todo/{name}"):
            if head_ref in seen_blobs:
                continue
            seen_blobs.add(head_ref)
            try:
                proc = subprocess.run(
                    ["git", "show", f"HEAD:{head_ref}"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout:
                    patterns.extend(_parse_allowed_test_edits(proc.stdout))
                    break
            except Exception:
                continue

    norm_low = rel.lower()
    base_low = Path(rel).name.lower()
    for pat in patterns:
        p = pat.replace("\\", "/").lstrip("./").lower()
        if not p:
            continue
        if norm_low == p or base_low == p or norm_low.endswith("/" + p):
            return True
        if fnmatch.fnmatch(norm_low, p) or fnmatch.fnmatch(base_low, p):
            return True
    return False


def handle_tool_event(payload: dict[str, Any], event_name: str, ledger_dir: Path | None) -> int:
    tool_name = str(payload.get("tool_name") or "").strip()
    if not tool_name or not tl.EVIDENCE_TOOLS_RE.match(tool_name):
        return 0

    session_id = payload.get("session_id")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    tool_response = payload.get("tool_response")
    tool_use_id = str(payload.get("tool_use_id") or payload.get("tool_call_id") or "")
    error_text = str(payload.get("error") or "")

    entry = tl.append_entry(
        session_id=session_id,
        event_name=event_name,
        tool_name=tool_name,
        tool_input=tool_input,
        tool_response=tool_response,
        tool_use_id=tool_use_id,
        error_text=error_text,
        ledger_dir=ledger_dir,
    )
    receipt = tl.format_receipt(entry)

    # Frozen-test repair nudge: warn immediately ONLY if editing an existing COMMITTED test file
    # (in HEAD) after a test/verify failure — never emit on brand-new untracked draft test files.
    # For pre-authorized `allowed_test_edits:` files in HEAD, emit a clear `--test-changes` reminder instead.
    target_path = str(entry.get("target") or "")
    if (
        event_name == "PostToolUse"
        and entry.get("category") == "edit"
        and TEST_FILE_RE.search(target_path)
        and _is_committed_in_head(target_path)
    ):
        if _is_preauthorized_test_edit(target_path):
            receipt += (
                "\n[ALLOWED-TEST-EDIT] This committed test is pre-authorized in HEAD task `allowed_test_edits:`. "
                "If you modified or removed existing assertions, pass `--test-changes \"<reason>\"` to "
                "`npm run task:submit` (required by the pre-commit ledger gate)."
            )
        else:
            prior_entries = tl.load_session_entries(session_id, ledger_dir)
            if _has_prior_test_failure(prior_entries, int(entry.get("seq") or 0)):
                receipt += (
                    "\n[FROZEN-TEST WARN] Existing committed test modified after a test/verify failure: "
                    "committed tests are frozen by default (only additive new tests/assertions are allowed unless "
                    "this file is pre-authorized in HEAD task allowed_test_edits:). Never skip, comment out, or "
                    "rewrite existing assertions; if the frozen test contradicts inputs/assignment.xlsx or approved "
                    "docs/, stop with state: BLOCKED and blocker: FROZEN_TEST_CONFLICT for reviewer/senior decision."
                )

    if (
        entry.get("category") == "shell"
        and entry.get("status") == "FAIL"
        and TEST_CMD_RE.search(target_path)
    ):
        all_entries = tl.load_session_entries(session_id, ledger_dir)
        streak = 0
        for rec in reversed(all_entries):
            if rec.get("category") != "shell":
                continue
            rec_target = str(rec.get("target") or "")
            if not TEST_CMD_RE.search(rec_target):
                continue
            if rec.get("status") == "FAIL":
                streak += 1
            elif rec.get("status") in ("PASS", "OK"):
                break
        if streak == 2:
            receipt += (
                "\n[AUTO-PLAN NOTICE] 2/3 consecutive verification failures: inspect the spilled log one "
                "subcommand per call (e.g. `npm run out -- errors latest`, then `npm run out -- sections latest` "
                "or `npm run out -- slice latest 1 40`) before editing. "
                "A 3rd consecutive failure automatically opens a mandatory planning subtask."
            )
        elif streak >= 3:
            receipt += (
                "\n[AUTO-PLAN TRIGGERED] 3+ consecutive verification failures: the next guard check will "
                "open a mandatory planning subtask (run `npm run task:subtask-next`, inspect `.tool-out/` "
                "via `npm run out`, and split remaining work with `npm run task:subtask-create-batch`)."
            )

    emit_json(
        {
            "hookSpecificOutput": {
                "hookEventName": event_name,
                "additionalContext": receipt,
            }
        }
    )
    return 0


def _collect_session_written_docs(entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Return (rel_path, content) for markdown docs/tasks written during this session."""
    paths: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        if entry.get("category") != "edit":
            continue
        target = str(entry.get("target") or "")
        if not target.endswith(".md"):
            continue
        if not (target.startswith("tasks/") or target.startswith("docs/agent-interview/")):
            continue
        if target not in seen:
            seen.add(target)
            paths.append(target)

    out: list[tuple[str, str]] = []
    for rel in paths:
        full = tl.ROOT / rel
        if full.exists() and full.is_file():
            try:
                out.append((rel, full.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
    return out


def audit_stop_claims(
    *,
    last_message: str,
    entries: list[dict[str, Any]],
    written_docs: list[tuple[str, str]] | None = None,
    check_ide_exists: bool = True,
    require_end_turn: bool = True,
) -> list[str]:
    """Return list of blocking violation descriptions, or [] if clean."""
    violations: list[str] = []
    if require_end_turn and not has_end_turn_marker(last_message):
        violations.append(
            f"Missing explicit `{END_TURN_MARKER}` marker on the final line. "
            "If you stopped accidentally without calling a tool (e.g. after context compaction or announcing a command with `:`), "
            "invoke the tool NOW instead of ending the turn. "
            f"Only put `{END_TURN_MARKER}` alone on the final line when you intentionally hand control back to the user."
        )
    by_token = {str(e.get("token")): e for e in entries if e.get("token")}

    texts_to_scan: list[tuple[str, str]] = [("assistant response", last_message or "")]
    if written_docs:
        texts_to_scan.extend(written_docs)

    # 1. Validate every cited EV- token in response and session-written task/interview docs
    for source_label, text in texts_to_scan:
        for line in text.splitlines():
            tokens = [m.group(0) for m in tl.TOKEN_RE.finditer(line)]
            for tok in tokens:
                rec = by_token.get(tok)
                if rec is None:
                    violations.append(
                        f"Fabricated or cross-session token `{tok}` in {source_label}: not found in this session's ledger."
                    )
                    continue
                if rec.get("status") == "FAIL" and POSITIVE_STATUS_RE.search(line) and not NEGATION_RE.search(line):
                    violations.append(
                        f"Status mismatch for `{tok}` in {source_label}: ledger recorded FAIL ({rec.get('tool_name')}: {rec.get('target')}), cannot claim PASS."
                    )

    # 2. Unresolved [IDE-CHECK FAIL] for any src/ file touched in this session
    broken_ide = tl.unresolved_ide_failures(entries, check_exists=check_ide_exists)
    if broken_ide:
        violations.append(
            "Unresolved [IDE-CHECK FAIL] in this session for: "
            + ", ".join(broken_ide)
            + ". Fix and confirm [IDE-CHECK PASS] before stopping."
        )

    # 3. Unverified live MCP lookup claim
    has_ok_mcp = any(
        e.get("category") == "mcp" and e.get("status") in ("OK", "PASS")
        for e in entries
    )
    if not has_ok_mcp:
        for source_label, text in texts_to_scan:
            for line in text.splitlines():
                if MCP_CLAIM_RE.search(line) and not NEGATION_RE.search(line):
                    violations.append(
                        f"Unverified live MCP claim in {source_label} ('{line.strip()[:110]}'): "
                        "0 successful MCP calls in this session's ledger. Call the MCP tool or retract the claim."
                    )
                    break

    # 4. Unverified `npm run verify` PASS claim when edits happened or first-person execution is asserted
    has_any_edit = any(e.get("category") == "edit" for e in entries)
    last_src_edit_seq = max(
        (int(e.get("seq") or 0) for e in entries if e.get("category") == "edit" and str(e.get("target") or "").startswith("src/")),
        default=0,
    )
    last_verify_pass_seq = max(
        (
            int(e.get("seq") or 0)
            for e in entries
            if e.get("category") == "shell"
            and e.get("status") == "PASS"
            and ("npm run verify" in str(e.get("target") or "").lower() or "verify-local-ci" in str(e.get("target") or "").lower())
        ),
        default=0,
    )

    for source_label, text in texts_to_scan:
        should_check_verify = has_any_edit or bool(FIRST_PERSON_RUN_RE.search(text))
        if not should_check_verify:
            continue
        for line in text.splitlines():
            if VERIFY_CLAIM_RE.search(line) and not NEGATION_RE.search(line):
                if last_verify_pass_seq == 0:
                    violations.append(
                        f"Unverified `npm run verify` PASS claim in {source_label}: "
                        "no passing `npm run verify` call exists in this session's ledger. Run `npm run verify` now and cite its [LEDGER EV-...] token."
                    )
                    break
                if last_src_edit_seq > last_verify_pass_seq:
                    violations.append(
                        f"Stale `npm run verify` PASS claim in {source_label}: "
                        f"src/ was modified (seq {last_src_edit_seq}) after the last passing verify (seq {last_verify_pass_seq}). Re-run `npm run verify`."
                    )
                    break

    return violations


MAX_CONSEC_STOP_BLOCKS = 1


def _stop_state_path(session_id: str | None, ledger_dir: Path | None) -> Path:
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    return base / f"{tl.sanitize_session_id(session_id)}.stop-state.json"


def _load_stop_state(path: Path) -> dict[str, int] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            return {
                "last_tool_seq": int(data.get("last_tool_seq", -1)),
                "last_transcript_offset": int(data.get("last_transcript_offset", -1)),
                "consec_blocks": int(data.get("consec_blocks", 0)),
            }
    except (OSError, ValueError, TypeError):
        return None
    return None


def _save_stop_state(
    path: Path,
    last_tool_seq: int,
    last_transcript_offset: int,
    consec_blocks: int,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "last_tool_seq": last_tool_seq,
                "last_transcript_offset": last_transcript_offset,
                "consec_blocks": consec_blocks,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _get_transcript_size(transcript_path: str | None) -> int:
    if not transcript_path:
        return -1
    try:
        return Path(transcript_path).stat().st_size
    except OSError:
        return -1


def _transcript_has_tool_result_since(transcript_path: str | None, offset: int) -> bool:
    """Return True if Qwen Code appended any tool_result record since byte offset.

    Read-only tools (read_file, grep_search, glob, list_directory) are intentionally
    excluded from the tool ledger to prevent context bloat, so checking the session
    transcript delta catches ALL tool progress with O(delta) cost.
    """
    if not transcript_path or offset < 0:
        return False
    path = Path(transcript_path)
    try:
        if path.stat().st_size <= offset:
            return False
        with path.open("rb") as fh:
            fh.seek(offset)
            for raw_line in fh:
                if b"tool_result" not in raw_line:
                    continue
                try:
                    rec = json.loads(raw_line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and rec.get("type") == "tool_result":
                    return True
    except OSError:
        return False
    return False


MAX_SESSION_COMPACTIONS = 2


def _max_session_compactions() -> int:
    import os

    raw = os.environ.get("HARNESS_MAX_SESSION_COMPACTIONS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return MAX_SESSION_COMPACTIONS


def _compacted_marker_path(session_id: str | None, ledger_dir: Path | None) -> Path:
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    return base / f"{tl.sanitize_session_id(session_id)}.compacted.json"


def _current_branch_fast(root: Path = ROOT) -> str:
    head = root / ".git" / "HEAD"
    if head.is_file():
        try:
            text = head.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("ref: refs/heads/"):
                return text[len("ref: refs/heads/"):].strip()
        except OSError:
            pass
    return ""


def _read_compaction_marker(session_id: str | None, ledger_dir: Path | None) -> dict[str, Any] | None:
    marker = _compacted_marker_path(session_id, ledger_dir)
    if not marker.exists():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _is_compaction_halted(session_id: str | None, ledger_dir: Path | None) -> bool:
    data = _read_compaction_marker(session_id, ledger_dir)
    if data is None:
        return False
    sess_count = int(data.get("session_compaction_count") or 1)
    return sess_count >= _max_session_compactions()


def handle_pre_compact_event(payload: dict[str, Any]) -> int:
    """Inject preservation directives into Qwen Code's compaction summarizer prompt."""
    _ = payload
    instructions = (
        "CRITICAL PRESERVATION RULES FOR SUMMARY:\n"
        "1. Preserve verbatim: active task ID, git branch (`task/<id>`), exact file paths created/modified under deliverable and doc directories, "
        "exact symbol/interface/parameter names, and domain contract requirements.\n"
        "2. Preserve verbatim: every unresolved error/warning from project verification (`verify`), linters, test suites, "
        "or domain verifiers (including exact file:line and rule/check name), plus what has ALREADY passed so it is not re-done.\n"
        "3. Preserve the exact next concrete tool call needed to finish and run verification + `task:submit`.\n"
        "4. Note explicitly: the full task spec and role rules will be re-injected verbatim by `SessionStart(compact)`; "
        "do NOT waste summary space paraphrasing general workflow boilerplate."
    )
    emit_json(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreCompact",
                "additionalContext": instructions,
            }
        }
    )
    return 0


def handle_session_start_event(payload: dict[str, Any], root: Path = ROOT) -> int:
    """On SessionStart(source='compact'), verbatim re-inject active task spec, role rules, and git WIP."""
    import subprocess

    source = str(payload.get("source") or "").strip().lower()
    if source != "compact":
        return 0

    branch = _current_branch_fast(root)
    if not branch:
        try:
            proc = subprocess.run(
                ["git", "branch", "--show-current"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                branch = proc.stdout.strip()
        except Exception:
            branch = ""

    sections: list[str] = [
        "[POST-COMPACT VERBATIM RESTORE — AUTHORITATIVE UNSUMMARIZED CONTEXT]",
        f"- Active git branch: `{branch or '(unknown)'}`",
        "- CRITICAL EXECUTION RULES AFTER COMPACTION:\n"
        "  1. Invoke tools directly in every working turn — NEVER narrate an action ending with `:` without a tool call.\n"
        "  2. Rely on the verbatim task specification and role rules below (never guess missing requirements from memory).\n"
        "  3. For an active child task (`<root-id>-NN`), resume with `npm run task:subtask-next`, finish only that child, and call `npm run task:subtask-done -- <child-id>`; never submit the root from child context.\n"
        "  4. For a root task with children, use `npm run task:subtask-next` until it reports `ALL_SUBTASKS_DONE`; then run `npm run verify` (10/10 PASS) and `npm run task:submit`.",
    ]

    # Live WIP files on disk
    try:
        st_proc = subprocess.run(
            ["git", "status", "--short"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        diff_proc = subprocess.run(
            ["git", "diff", "--stat"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        status_out = (st_proc.stdout or "").strip()
        diff_out = (diff_proc.stdout or "").strip()
        wip_block = "### Live Workspace WIP (`git status --short` / `git diff --stat`)\n"
        wip_block += f"```text\n{status_out or '(clean)'}\n```"
        if diff_out:
            wip_block += f"\n```text\n{diff_out}\n```"
        sections.append(wip_block)
    except Exception:
        pass

    # Active task file verbatim. On a task branch, inject the one active child
    # leaf so a resumed session gets the smallest actionable task context.
    task_file, subtask_conflict = _select_active_task_file(root, branch)
    if subtask_conflict:
        sections.append(f"### Task Family State Error\n{subtask_conflict}")

    if task_file is not None and task_file.is_file():
        rel_task = task_file.relative_to(root).as_posix()
        task_text = task_file.read_text(encoding="utf-8", errors="replace").strip()
        if len(task_text) > 14000:
            task_text = task_text[:14000] + "\n... [truncated at 14000 chars; read file directly if needed]"
        sections.append(f"### Active Task Specification (`{rel_task}` — VERBATIM)\n{task_text}")

    # Active developer role rules verbatim
    skill_path = root / "worker" / "skills" / "roles" / "developer" / "SKILL.md"
    if skill_path.is_file():
        skill_text = skill_path.read_text(encoding="utf-8", errors="replace").strip()
        sections.append(f"### Developer Role Rules (`worker/skills/roles/developer/SKILL.md` — VERBATIM)\n{skill_text}")

    emit_json(
        {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "\n\n".join(sections),
            }
        }
    )
    return 0


def handle_post_compact_event(payload: dict[str, Any], ledger_dir: Path | None) -> int:
    """Record compaction counts so PreToolUse halts once MAX_SESSION_COMPACTIONS is reached."""
    session_id = payload.get("session_id")
    trigger = str(payload.get("trigger") or "auto").strip().lower()
    branch = _current_branch_fast()
    base = ledger_dir or tl.DEFAULT_LEDGER_DIR
    base.mkdir(parents=True, exist_ok=True)

    branch_count = 1
    if branch.startswith("task/"):
        counts_path = base / "task-compactions.json"
        counts: dict[str, int] = {}
        if counts_path.exists():
            try:
                loaded = json.loads(counts_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(loaded, dict):
                    counts = {str(k): int(v) for k, v in loaded.items()}
            except (OSError, ValueError, TypeError):
                counts = {}
        branch_count = counts.get(branch, 0) + 1
        counts[branch] = branch_count
        counts_path.write_text(json.dumps(counts, indent=2, ensure_ascii=False), encoding="utf-8")

    marker_path = _compacted_marker_path(session_id, ledger_dir)
    prev = _read_compaction_marker(session_id, ledger_dir)
    session_count = (int(prev.get("session_compaction_count") or 0) + 1) if prev is not None else 1
    marker_data = {
        "session_id": str(session_id or ""),
        "trigger": trigger,
        "branch": branch,
        "session_compaction_count": session_count,
        "branch_compaction_count": branch_count,
        "timestamp": str(payload.get("timestamp") or ""),
    }
    marker_path.write_text(json.dumps(marker_data, ensure_ascii=False), encoding="utf-8")
    return 0


def handle_stop_event(payload: dict[str, Any], ledger_dir: Path | None) -> int:
    session_id = payload.get("session_id")
    # Never try to wake up a session that reached the hard compaction-stop limit;
    # let it exit cleanly for fresh-session handoff. Compaction #1 stays protected by [END_TURN].
    if _is_compaction_halted(session_id, ledger_dir):
        return 0

    last_message = str(payload.get("last_assistant_message") or "")
    transcript_path = str(payload.get("transcript_path") or "") or None
    current_transcript_offset = _get_transcript_size(transcript_path)
    entries = tl.load_session_entries(session_id, ledger_dir)
    current_tool_seq = max(
        (int(e.get("seq") or 0) for e in entries if e.get("category") in ("shell", "edit", "mcp", "web")),
        default=0,
    )
    state_path = _stop_state_path(session_id, ledger_dir)
    prev_state = _load_stop_state(state_path)

    consec_blocks = 0
    if prev_state is not None:
        has_tool_progress = current_tool_seq > prev_state["last_tool_seq"] or _transcript_has_tool_result_since(
            transcript_path, prev_state["last_transcript_offset"]
        )
        if not has_tool_progress:
            consec_blocks = prev_state["consec_blocks"]

    # Qwen Code sets stop_hook_active=True for the entire rest of a prompt_id even after
    # the agent wakes up and executes new tool calls. Only bypass when no prior state exists
    # (external/synthetic anti-loop) or we hit MAX_CONSEC_STOP_BLOCKS without any tool progress.
    if payload.get("stop_hook_active") is True:
        if prev_state is None or consec_blocks >= MAX_CONSEC_STOP_BLOCKS:
            return 0

    written_docs = _collect_session_written_docs(entries)

    violations = audit_stop_claims(
        last_message=last_message,
        entries=entries,
        written_docs=written_docs,
    )
    if violations:
        _save_stop_state(state_path, current_tool_seq, current_transcript_offset, consec_blocks + 1)
        reason = "STOP BLOCKED (Tool Evidence Ledger):\n" + "\n".join(f"- {v}" for v in violations)
        emit_json({"decision": "block", "reason": reason})
    elif prev_state is not None:
        _save_stop_state(state_path, current_tool_seq, current_transcript_offset, 0)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Qwen Code Tool Evidence Ledger hook.")
    parser.add_argument(
        "--event",
        required=True,
        choices=("post", "failure", "stop", "pre-compact", "post-compact", "session-start"),
    )
    parser.add_argument("--ledger-dir", default="", help="Optional override for ledger directory (testing).")
    parser.add_argument("--payload-file", default="", help="Optional JSON file instead of stdin (testing).")
    args = parser.parse_args()

    ledger_dir = Path(args.ledger_dir) if args.ledger_dir else None
    payload = read_stdin_payload(args.payload_file or None)

    if args.event == "post":
        return handle_tool_event(payload, "PostToolUse", ledger_dir)
    if args.event == "failure":
        return handle_tool_event(payload, "PostToolUseFailure", ledger_dir)
    if args.event == "pre-compact":
        return handle_pre_compact_event(payload)
    if args.event == "post-compact":
        return handle_post_compact_event(payload, ledger_dir)
    if args.event == "session-start":
        return handle_session_start_event(payload)
    return handle_stop_event(payload, ledger_dir)


if __name__ == "__main__":
    raise SystemExit(main())
