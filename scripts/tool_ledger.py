#!/usr/bin/env python3
"""Append-only Tool Evidence Ledger shared by Qwen Code hooks and pre-commit verification.

Records evidence-bearing tool executions into `.supervisor/ledger/<session_id>.jsonl`
(outside local agent read/write permissions) and issues unforgeable receipt tokens
`EV-<seq>-<hex6>` that agents cite in Completion Records and that Stop / pre-commit
hooks deterministically verify.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LEDGER_DIR = ROOT / ".supervisor" / "ledger"

TOKEN_RE = re.compile(r"\bEV-(\d{3,})-([0-9a-f]{6})\b")
EXIT_CODE_RE = re.compile(r"(?:exit\s*code|returncode|exit)\s*[:=]\s*(-?\d+)", re.IGNORECASE)

EVIDENCE_TOOLS_RE = re.compile(
    r"^(?:run_shell_command|edit|write_file|replace|tool_call|tool_search|web_fetch|web_search|mcp__.*)$",
    re.IGNORECASE,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sanitize_session_id(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return "default"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw.strip())
    return cleaned[:96] or "default"


def ledger_path_for(session_id: str | None, ledger_dir: Path | None = None) -> Path:
    base = ledger_dir or DEFAULT_LEDGER_DIR
    return base / f"{sanitize_session_id(session_id)}.jsonl"


WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:[\\/]+[Uu]sers[\\/]+[A-Za-z0-9._-]+")
POSIX_USER_PATH_RE = re.compile(r"(?P<pre>^|[\s\"'`(])(?:/Users/|/home/)[A-Za-z0-9._-]+")


def _redact_local_paths(text: str, root: Path = ROOT) -> str:
    """Replace absolute workspace root with `<REPO>` and any remaining user-home path with `<USER_HOME>`."""
    out = text
    resolved = root.resolve()
    # Replace both backslash and forward-slash forms of the repo root first
    variants = sorted({str(resolved), resolved.as_posix()}, key=len, reverse=True)
    for variant in variants:
        if variant:
            out = re.sub(re.escape(variant), "<REPO>", out, flags=re.IGNORECASE)
    out = WIN_USER_PATH_RE.sub("<USER_HOME>", out)
    out = POSIX_USER_PATH_RE.sub(r"\g<pre><USER_HOME>", out)
    return out


def sanitize_shell_command(cmd: str, root: Path = ROOT) -> str:
    """Normalize a shell command for ledger storage & tool_evidence without local user paths.

    Strips Qwen's leading `cd /d <REPO> && ` wrapper and redacts any remaining local
    user-home paths so `tool_evidence` stays portable and gitleaks-clean.
    """
    collapsed = re.sub(r"\s+", " ", (cmd or "").strip())
    if not collapsed:
        return ""
    sanitized = _redact_local_paths(collapsed, root=root)
    # Strip boilerplate `cd /d <REPO> && ` / `cd "<REPO>" && ` / `Set-Location <REPO>; ` prefix
    sanitized = re.sub(
        r"^(?:cd(?:\s+/d)?|Set-Location)\s+['\"]?<REPO>['\"]?\s*(?:&&|;)\s*",
        "",
        sanitized,
        flags=re.IGNORECASE,
    )
    return sanitized.strip()[:240]


def normalize_target(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    candidate = Path(text)
    try:
        resolved = candidate.resolve() if candidate.is_absolute() else (ROOT / candidate).resolve()
        rel = resolved.relative_to(ROOT)
        return rel.as_posix()
    except (OSError, ValueError):
        return _redact_local_paths(text).replace("\\", "/")[:200]


def classify_tool(tool_name: str, tool_input: dict[str, Any] | None = None) -> tuple[str, str]:
    """Return (category, normalized_target) for a tool invocation."""
    name = (tool_name or "unknown").strip()
    low = name.lower()
    inp = tool_input if isinstance(tool_input, dict) else {}

    if low in ("run_shell_command", "shell", "bash"):
        cmd = str(inp.get("command") or inp.get("cmd") or "").strip()
        return "shell", sanitize_shell_command(cmd)

    if low in ("edit", "write_file", "replace"):
        fp = str(inp.get("file_path") or inp.get("path") or inp.get("target_file") or "")
        return "edit", normalize_target(fp)

    if low == "tool_call":
        target_tool = str(inp.get("name") or inp.get("tool") or "").strip()
        if any(k in target_tool.lower() for k in ("mcp__", "context7", "exa", "nimbus")):
            return "mcp", target_tool[:200]
        return "tool_call", target_tool[:200]

    if low.startswith("mcp__") or any(k in low for k in ("context7", "exa", "nimbus")):
        query = str(inp.get("query") or inp.get("libraryName") or inp.get("libraryId") or inp.get("url") or "").strip()
        target = f"{name}({query[:80]})" if query else name
        return "mcp", target

    if low in ("web_fetch", "web_search", "tool_search"):
        q = str(inp.get("url") or inp.get("query") or "").strip()
        return "web" if low.startswith("web_") else "discovery", f"{name}({q[:120]})" if q else name

    if low == "ide_check":
        fp = str(inp.get("file_path") or "")
        return "ide_check", normalize_target(fp)

    return "other", name


def extract_exit_code_and_status(
    tool_name: str,
    tool_response: Any,
    event_name: str = "PostToolUse",
    error_text: str = "",
) -> tuple[str, int | None, str]:
    """Infer (status, exit_code, short_error) from Qwen Code hook input."""
    if event_name == "PostToolUseFailure":
        err = (error_text or _stringify_response(tool_response))[:240]
        return "FAIL", _find_exit_code(err), err

    err_field = ""
    raw_text = ""
    exit_code: int | None = None

    if isinstance(tool_response, dict):
        if isinstance(tool_response.get("exit_code"), int):
            exit_code = tool_response["exit_code"]
        elif isinstance(tool_response.get("exitCode"), int):
            exit_code = tool_response["exitCode"]
        if tool_response.get("error"):
            err_field = str(tool_response["error"]).strip()
        raw_text = _stringify_response(tool_response)
    else:
        raw_text = _stringify_response(tool_response)

    if exit_code is None:
        exit_code = _find_exit_code(err_field or raw_text)

    if err_field or (exit_code is not None and exit_code != 0):
        return "FAIL", exit_code, (err_field or raw_text)[:240]

    low_name = (tool_name or "").lower()
    if low_name in ("run_shell_command", "shell", "bash"):
        return "PASS", 0 if exit_code is None else exit_code, ""
    return "OK", exit_code, ""


def _stringify_response(resp: Any) -> str:
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        parts: list[str] = []
        for key in ("output", "stdout", "stderr", "error", "llmContent", "returnDisplay", "message"):
            val = resp.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
        if parts:
            return "\n".join(parts)
        return json.dumps(resp, ensure_ascii=False)
    return str(resp)


def _find_exit_code(text: str) -> int | None:
    if not text:
        return None
    matches = EXIT_CODE_RE.findall(text)
    if not matches:
        return None
    try:
        return int(matches[-1])
    except ValueError:
        return None


def _next_sequence(path: Path) -> int:
    if not path.exists():
        return 1
    count = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.strip():
                count += 1
    return count + 1


def append_entry(
    *,
    session_id: str | None,
    event_name: str,
    tool_name: str,
    tool_input: dict[str, Any] | None = None,
    tool_response: Any = None,
    tool_use_id: str = "",
    error_text: str = "",
    status_override: str | None = None,
    detail: str = "",
    ledger_dir: Path | None = None,
) -> dict[str, Any]:
    """Append a single evidence record to the session JSONL ledger and return it."""
    base = ledger_dir or DEFAULT_LEDGER_DIR
    base.mkdir(parents=True, exist_ok=True)
    safe_sid = sanitize_session_id(session_id)
    path = base / f"{safe_sid}.jsonl"

    seq = _next_sequence(path)
    token = f"EV-{seq:03d}-{secrets.token_hex(3)}"
    category, target = classify_tool(tool_name, tool_input)
    status, exit_code, err = extract_exit_code_and_status(
        tool_name=tool_name,
        tool_response=tool_response,
        event_name=event_name,
        error_text=error_text,
    )
    if status_override:
        status = status_override

    entry: dict[str, Any] = {
        "seq": seq,
        "token": token,
        "ts": utc_now_iso(),
        "session_id": safe_sid,
        "event": event_name,
        "tool_name": tool_name,
        "tool_use_id": tool_use_id,
        "category": category,
        "target": target,
        "status": status,
        "exit_code": exit_code,
        "error": err or detail[:240],
    }

    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    latest = {
        "session_id": safe_sid,
        "ledger_file": path.name,
        "updated_at": entry["ts"],
        "last_seq": seq,
        "last_token": token,
    }
    latest_path = base / "latest.json"
    latest_tmp = base / f"latest.{os.getpid()}.tmp"
    latest_tmp.write_text(json.dumps(latest, indent=2) + "\n", encoding="utf-8")
    latest_tmp.replace(latest_path)
    return entry


def record_ide_check(
    *,
    session_id: str | None,
    rel_posix: str,
    passed: bool,
    detail: str = "",
    ledger_dir: Path | None = None,
) -> dict[str, Any]:
    """Record a PostToolUse [IDE-CHECK PASS/FAIL] verdict in the ledger."""
    return append_entry(
        session_id=session_id,
        event_name="IdeCheck",
        tool_name="ide_check",
        tool_input={"file_path": rel_posix},
        status_override="PASS" if passed else "FAIL",
        detail=detail,
        ledger_dir=ledger_dir,
    )


def format_receipt(entry: dict[str, Any]) -> str:
    """Format a compact, HTML-safe receipt line (avoiding < and >) for additionalContext."""
    token = entry["token"]
    tool = entry["tool_name"]
    target = entry.get("target") or ""
    status = entry.get("status") or "OK"
    exit_code = entry.get("exit_code")
    suffix = f" exit={exit_code}" if exit_code is not None else ""
    if status == "FAIL":
        return f"[LEDGER {token}] FAIL {tool}: {target} | status=FAIL{suffix} (Do NOT report PASS for this token)"
    return f"[LEDGER {token}] {tool}: {target} | status={status}{suffix}"


def load_session_entries(session_id: str | None, ledger_dir: Path | None = None) -> list[dict[str, Any]]:
    path = ledger_path_for(session_id, ledger_dir)
    if not path.exists():
        return []
    return _read_jsonl(path)


def load_all_entries(ledger_dir: Path | None = None) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Return (entries_by_token, all_entries_in_mtime_order)."""
    base = ledger_dir or DEFAULT_LEDGER_DIR
    if not base.exists():
        return {}, []
    by_token: dict[str, dict[str, Any]] = {}
    all_entries: list[dict[str, Any]] = []
    for jf in sorted(base.glob("*.jsonl"), key=lambda p: p.stat().st_mtime):
        for entry in _read_jsonl(jf):
            tok = entry.get("token")
            if isinstance(tok, str):
                by_token[tok] = entry
            all_entries.append(entry)
    return by_token, all_entries


def load_latest_session(
    ledger_dir: Path | None = None,
    max_age_minutes: int | None = 180,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Return (session_id, entries) for the most recently updated ledger within max_age_minutes."""
    base = ledger_dir or DEFAULT_LEDGER_DIR
    latest_path = base / "latest.json"
    if not latest_path.exists():
        return None, []
    try:
        meta = json.loads(latest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, []
    sid = meta.get("session_id")
    updated = meta.get("updated_at")
    if not sid:
        return None, []
    if max_age_minutes is not None and isinstance(updated, str):
        try:
            dt = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            age_min = (datetime.now(timezone.utc) - dt).total_seconds() / 60.0
            if age_min > max_age_minutes:
                return None, []
        except ValueError:
            pass
    return sid, load_session_entries(sid, base)


def _is_full_verify_pass(entry: dict[str, Any]) -> bool:
    if entry.get("category") != "shell" or str(entry.get("status") or "").upper() != "PASS":
        return False
    target = str(entry.get("target") or "").lower()
    return (
        "npm run verify" in target
        or "verify-local-ci" in target
        or "npm run validate" in target
    )


def unresolved_ide_failures(entries: list[dict[str, Any]], check_exists: bool = True) -> list[str]:
    """Return src/ files whose latest ide_check entry is FAIL (cleared by a later full verify PASS)."""
    latest_by_file: dict[str, str] = {}
    for entry in entries:
        if _is_full_verify_pass(entry):
            latest_by_file.clear()
            continue
        if entry.get("category") == "ide_check":
            target = entry.get("target") or ""
            if target:
                latest_by_file[target] = str(entry.get("status") or "")
    broken: list[str] = []
    for rel_posix, status in sorted(latest_by_file.items()):
        if status != "FAIL":
            continue
        if check_exists and not (ROOT / rel_posix).exists():
            continue
        broken.append(rel_posix)
    return broken


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rows
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows
