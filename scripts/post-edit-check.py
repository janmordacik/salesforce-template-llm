#!/usr/bin/env python3
"""Universal PostToolUse hook: immediate file-scoped validator driven by `harness.json`.

Reads PostToolUse JSON from stdin (or accepts `--file <path>` for manual/test runs),
matches the edited file against `postEditChecks[]` in `<repo-root>/harness.json`,
executes each configured check (e.g. compiler, linter, physical/domain verifier),
and returns concise diagnostics via `hookSpecificOutput.additionalContext`.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402

MAX_OUTPUT_LINES = 20
SUBPROCESS_TIMEOUT_SEC = 25
META_WARN_RE = re.compile(r"(?:CT-META-001|missing\s+[^\s]+-meta\.xml)", re.IGNORECASE)


def _extract_meta_warning(output: str, rel_path: Path) -> str:
    if not output:
        return ""
    for line in output.splitlines():
        if META_WARN_RE.search(line):
            return f"missing sibling {rel_path.name}-meta.xml (create it before npm run verify)"
    return ""


def _resolve_eslint_cmd(root: Path) -> list[str]:
    eslint_bin = root / "node_modules" / "eslint" / "bin" / "eslint.js"
    if eslint_bin.exists():
        return [shutil.which("node") or "node", str(eslint_bin)]
    return [shutil.which("npx") or "npx", "--no-install", "eslint"]


def _expand_cmd_template(cmd_template: list[str], *, root: Path, rel_path: Path) -> list[str]:
    rel_posix = rel_path.as_posix()
    abs_path = str((root / rel_path).resolve())
    stem = rel_path.stem
    expanded: list[str] = []
    for raw in cmd_template:
        tok = str(raw)
        if tok == "{eslint}":
            expanded.extend(_resolve_eslint_cmd(root))
            continue
        tok = (
            tok.replace("{python}", sys.executable)
            .replace("{file}", rel_posix)
            .replace("{file_abs}", abs_path)
            .replace("{stem}", stem)
            .replace("{root}", str(root))
        )
        expanded.append(tok)
    return expanded


def run_cmd(cmd: list[str], *, root: Path, timeout_sec: int = SUBPROCESS_TIMEOUT_SEC) -> tuple[int, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["HARNESS_TOOL_OUT_RAW"] = "1"
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    except FileNotFoundError:
        return 127, f"Command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"Timed out after {timeout_sec}s: {' '.join(cmd)}"
    combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
    return proc.returncode, combined


def _contains_identifier(text: str, token: str) -> bool:
    if not token or not text:
        return False
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", text) is not None


def filter_relevant_lines(output: str, rel_posix: str, stem: str) -> str:
    if not output:
        return ""
    rel_win = rel_posix.replace("/", "\\")
    lines = output.splitlines()
    matched = [
        line
        for line in lines
        if rel_posix in line
        or rel_win in line
        or _contains_identifier(line, stem)
        or line.startswith(("ERROR", "FAIL", "CONTRACT_"))
    ]
    return "\n".join(matched) if matched else output


def trim_lines(text: str, limit: int = MAX_OUTPUT_LINES) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) <= limit:
        return "\n".join(lines)
    omitted = len(lines) - limit
    return "\n".join(lines[:limit] + [f"... ({omitted} more lines truncated)"])


def _rule_matches_file(rule: dict[str, Any], rel_path: Path, cfg: hc.HarnessConfig) -> bool:
    rel_posix = rel_path.as_posix()
    name_lower = rel_path.name.lower()
    suffix = rel_path.suffix.lower()

    prefixes = rule.get("pathPrefixes")
    if isinstance(prefixes, list) and prefixes:
        norm_prefixes = tuple(hc._norm_dir(str(p)) for p in prefixes if str(p).strip())
        if not any(rel_posix.startswith(pref) for pref in norm_prefixes):
            return False
    elif not cfg.is_deliverable_path(rel_posix):
        return False

    globs = [str(g) for g in (rule.get("globs") or []) if str(g).strip()]
    exts = [str(e).lower() for e in (rule.get("extensions") or []) if str(e).strip()]
    suffixes = [str(s).lower() for s in (rule.get("suffixes") or []) if str(s).strip()]

    if not globs and not exts and not suffixes:
        return True

    if exts and suffix in exts:
        return True
    if suffixes and any(name_lower.endswith(s) for s in suffixes):
        return True
    if globs and any(fnmatch.fnmatch(rel_posix, g) or fnmatch.fnmatch(rel_path.name, g) for g in globs):
        return True
    return False


def check_file(rel_path: Path, *, root: Path = DEFAULT_ROOT) -> tuple[bool, list[str], list[str]]:
    cfg = hc.load_harness_config(root)
    rel_posix = rel_path.as_posix()
    stem = rel_path.stem
    base_stem = rel_path.name.split(".", 1)[0]

    passed: list[str] = []
    failures: list[str] = []

    for rule in cfg.post_edit_checks:
        if not _rule_matches_file(rule, rel_path, cfg):
            continue
        cmd_tpl = rule.get("cmd")
        if not isinstance(cmd_tpl, list) or not cmd_tpl:
            continue
        name = str(rule.get("name") or "check").strip()
        ok_label = str(rule.get("okLabel") or f"{name} OK").strip()
        filter_to_file = bool(rule.get("filterToFile", False))
        unrelated_ok_label = str(rule.get("unrelatedOkLabel") or "").strip()
        timeout_sec = int(rule.get("timeoutSec") or SUBPROCESS_TIMEOUT_SEC)

        cmd = _expand_cmd_template(cmd_tpl, root=root, rel_path=rel_path)
        code, out = run_cmd(cmd, root=root, timeout_sec=timeout_sec)
        if code == 0:
            meta_warn = _extract_meta_warning(out, rel_path)
            passed.append(f"{ok_label} (WARN: {meta_warn})" if meta_warn else ok_label)
            continue

        if filter_to_file:
            rel_win = rel_posix.replace("/", "\\")
            is_related = (
                (rel_posix in out)
                or (rel_win in out)
                or _contains_identifier(out, stem)
                or _contains_identifier(out, base_stem)
            )
            if is_related:
                relevant = filter_relevant_lines(out, rel_posix, base_stem or stem)
                failures.append(f"[{name} exit {code}]\n{trim_lines(relevant)}")
            elif unrelated_ok_label:
                passed.append(unrelated_ok_label)
        else:
            failures.append(f"[{name} exit {code}]\n{trim_lines(out)}")

    return len(failures) == 0, passed, failures


def resolve_target(raw_path: str, *, root: Path = DEFAULT_ROOT) -> Path | None:
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = (root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        rel = candidate.relative_to(root.resolve())
    except ValueError:
        return None
    if not candidate.exists() or not candidate.is_file():
        return None
    cfg = hc.load_harness_config(root)
    rel_posix = rel.as_posix()
    # Allow deliverable paths OR any path explicitly matched by a postEditChecks pathPrefix
    if cfg.is_deliverable_path(rel_posix):
        return rel
    for rule in cfg.post_edit_checks:
        prefixes = rule.get("pathPrefixes")
        if isinstance(prefixes, list):
            for p in prefixes:
                if rel_posix.startswith(hc._norm_dir(str(p))):
                    return rel
    return None


def extract_hook_input_from_stdin() -> tuple[str, str]:
    if sys.stdin.isatty():
        return "", ""
    raw = sys.stdin.read().strip()
    if not raw:
        return "", ""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    session_id = str(payload.get("session_id") or "").strip()
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        for key in ("file_path", "path", "target_file"):
            val = tool_input.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip(), session_id
    return "", session_id


def record_to_ledger(session_id: str, rel_posix: str, ok: bool, detail: str, *, root: Path = DEFAULT_ROOT) -> None:
    if not session_id:
        return
    try:
        import tool_ledger as tl

        tl.record_ide_check(
            session_id=session_id,
            rel_posix=rel_posix,
            passed=ok,
            detail=detail,
            ledger_dir=root / ".supervisor" / "ledger",
        )
    except Exception:
        pass


def emit_hook_context(message: str) -> None:
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": message,
        }
    }
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PostToolUse immediate validator driven by harness.json.")
    parser.add_argument("--file", dest="file_path", help="Validate a specific file path directly.")
    parser.add_argument("--repo-root", default="", help="Override repository root (default: parent of scripts/).")
    args = parser.parse_args(argv)

    env_root = os.environ.get("HARNESS_REPO_ROOT", "").strip()
    root = Path(args.repo_root or env_root).resolve() if (args.repo_root or env_root) else DEFAULT_ROOT

    stdin_path, session_id = ("", "") if args.file_path else extract_hook_input_from_stdin()
    raw_path = args.file_path or stdin_path
    rel_path = resolve_target(raw_path, root=root)
    if rel_path is None:
        return 0

    ok, passed, failures = check_file(rel_path, root=root)
    if not passed and not failures:
        return 0

    if ok:
        record_to_ledger(session_id, rel_path.as_posix(), True, ", ".join(passed), root=root)
        emit_hook_context(f"[IDE-CHECK PASS] {rel_path.as_posix()}: {', '.join(passed)}")
    else:
        body = "\n\n".join(failures)
        record_to_ledger(session_id, rel_path.as_posix(), False, body[:240], root=root)
        emit_hook_context(
            f"[IDE-CHECK FAIL] Verification errors in {rel_path.as_posix()} "
            f"(fix now, or if transient mid multi-file edit, finish the paired file and re-check):\n{body}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
