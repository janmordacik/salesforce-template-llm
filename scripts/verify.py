#!/usr/bin/env python3
"""Universal, domain-agnostic project verification runner (`scripts/verify.py`).

Reads verification steps from `<repo-root>/harness.json` (`verify.steps[]`), executes each
step (either an arbitrary native `cmd: [...]` or an `npm: "<script>"` entry), spills the
full combined output to `.tool-out/verify-YYYYMMDDHHMMSS.out` (50-file rotation), and prints
a compact `[VERIFY-OUT]` summary compatible with `scripts/out-view.py` and Tool Evidence Ledger.

Works with zero Node.js dependency on non-JS projects (Python, Java, Go, hardware/CAD, etc.).
"""

from __future__ import annotations

import argparse
import datetime as dt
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

MAX_KEEP_FILES = 50
PREVIEW_MAX_LINE_CHARS = 180

SUMMARY_LINE_RE = re.compile(
    r"(?:^OK:\s|^Tests:\s|^Test Suites:\s|^PASS\b.*\btests?\b|\d+\s+passed|0\s+violations?|"
    r"Found\s+\d+\s+violation|All\s+\d+\s+files|Skipped|No\s+changed|Succeeded|DEPLOY\s+SUCCEEDED|"
    r"Dry-run|^Ran\s+\d+\s+tests?)",
    re.IGNORECASE,
)

FAILURE_LINE_RE = re.compile(
    r"(?:^FAIL\b|\bFAIL\b|\bERROR\b|\bError:|AssertionError|\bAssertion\s+Failed\b|SyntaxError|TypeError|ReferenceError|"
    r"BROKEN_|MISSING_|INVALID_|OUTSIDE_SYMLINK|Violation|Exception|Traceback|exit\s+[1-9]\d*|"
    r"Failed\s+\d+|[1-9]\d*\s+failed\b|^\s*●\s|^\s*✕\s|^\s*×\s|✗|✖|^\s*Class\.[A-Za-z0-9_.]+\s*:\s*line\s+\d+)",
    re.IGNORECASE,
)


def _truncate_line(line: str, max_chars: int = PREVIEW_MAX_LINE_CHARS) -> str:
    clean = line.replace("\r", "")
    if len(clean) <= max_chars:
        return clean
    return clean[: max(0, max_chars - 3)] + "..."


def _extract_failure_preview(lines: list[str], max_items: int = 5) -> list[tuple[int, str]]:
    picked: list[tuple[int, str]] = []
    seen: set[int] = set()
    for idx, raw in enumerate(lines):
        trimmed = raw.strip()
        if not trimmed:
            continue
        if FAILURE_LINE_RE.search(trimmed):
            picked.append((idx + 2, _truncate_line(trimmed)))
            seen.add(idx)
            if len(picked) >= max_items:
                break
    if not picked:
        for idx in range(len(lines) - 1, -1, -1):
            trimmed = lines[idx].strip()
            if not trimmed:
                continue
            if idx not in seen:
                picked.append((idx + 2, _truncate_line(trimmed)))
                if len(picked) >= max_items:
                    break
        picked.reverse()
    return picked


def _pick_step_summary(lines: list[str], code: int) -> str:
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    if not non_empty:
        return "ok" if code == 0 else f"exit {code}"
    if code == 0:
        for ln in reversed(non_empty):
            if ln.startswith(">") or ln.startswith("===") or ln.startswith("Warning:"):
                continue
            if SUMMARY_LINE_RE.search(ln):
                return _truncate_line(ln, 110)
        for ln in reversed(non_empty):
            if not (ln.startswith(">") or ln.startswith("===") or ln.startswith("Warning:")):
                return _truncate_line(ln, 110)
        return "ok"
    fail_preview = _extract_failure_preview(lines, 1)
    if fail_preview:
        return _truncate_line(fail_preview[0][1], 110)
    return _truncate_line(non_empty[-1], 110)


def _write_tool_out_file(root: Path, *, tool_name: str, status: str, exit_code: int, content: str) -> dict[str, Any]:
    out_dir = root / ".tool-out"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d%H%M%S")
    safe_tool = re.sub(r"[^a-zA-Z0-9._-]+", "-", tool_name).strip("-") or "verify"
    file_name = f"{safe_tool}-{stamp}.out"
    target = out_dir / file_name
    counter = 1
    while target.exists():
        file_name = f"{safe_tool}-{stamp}-{counter}.out"
        target = out_dir / file_name
        counter += 1

    normalized = content.replace("\r\n", "\n")
    body = normalized if normalized.endswith("\n") else normalized + "\n"
    body_lines = len(body.splitlines())
    total_lines = body_lines + 1
    created_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    header = (
        f"# tool={safe_tool} status={status} exit={exit_code} "
        f"lines={total_lines} bytes={len(body.encode('utf-8'))} created_at={created_at}\n"
    )
    full_text = header + body
    target.write_text(full_text, encoding="utf-8")

    # Rotate oldest .out files beyond MAX_KEEP_FILES
    out_files = sorted(
        (p for p in out_dir.iterdir() if p.is_file() and p.suffix == ".out"),
        key=lambda p: (p.stat().st_mtime, p.name),
    )
    for stale in out_files[: max(0, len(out_files) - MAX_KEEP_FILES)]:
        try:
            stale.unlink()
        except OSError:
            pass

    return {
        "fileName": file_name,
        "relPath": f".tool-out/{file_name}",
        "totalLines": total_lines,
        "totalBytes": len(full_text.encode("utf-8")),
    }


def _resolve_step_command(step: dict[str, Any], root: Path) -> tuple[list[str], str]:
    name = str(step.get("name") or "step").strip()
    if "cmd" in step and isinstance(step["cmd"], list) and step["cmd"]:
        resolved: list[str] = []
        for raw_tok in step["cmd"]:
            tok = str(raw_tok)
            tok = tok.replace("{python}", sys.executable).replace("{root}", str(root))
            resolved.append(tok)
        label = str(step.get("label") or f"{name}: {' '.join(step['cmd'])}")
        return resolved, label

    npm_script = str(step.get("npm") or "").strip()
    if npm_script:
        npm_exec = os.environ.get("npm_execpath")
        if npm_exec and Path(npm_exec).is_file():
            node_exe = shutil.which("node") or "node"
            return [node_exe, npm_exec, "run", npm_script], f"npm run {npm_script}"
        npm_bin = "npm.cmd" if sys.platform == "win32" else "npm"
        return [npm_bin, "run", npm_script], f"npm run {npm_script}"

    raise ValueError(f"Verify step '{name}' must define either 'cmd' (list) or 'npm' (script name).")


def _run_step(step: dict[str, Any], root: Path, env: dict[str, str]) -> dict[str, Any]:
    name = str(step.get("name") or step.get("npm") or "step").strip()
    cmd, label = _resolve_step_command(step, root)
    timeout_sec = int(step.get("timeoutSec") or 600)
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
        output = (proc.stdout or "") + (proc.stderr or "")
        code = proc.returncode
    except FileNotFoundError as exc:
        code = 127
        output = f"{label} could not start: {exc}\n"
    except subprocess.TimeoutExpired:
        code = 124
        output = f"{label} timed out after {timeout_sec}s\n"
    return {
        "scriptName": name,
        "label": label,
        "code": code,
        "skipped": False,
        "output": output,
    }


def _default_steps(root: Path) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    if (root / "scripts" / "validate-workbench.py").is_file():
        steps.append({"name": "validate:docs", "cmd": ["{python}", "scripts/validate-workbench.py"]})
    return steps


def run_verification(root: Path, *, verbose: bool = False) -> int:
    cfg = hc.load_harness_config(root)
    steps = list(cfg.verify_steps) if cfg.verify_steps else _default_steps(root)
    step_env = os.environ.copy()
    step_env["HARNESS_TOOL_OUT_RAW"] = "1"
    step_env["PYTHONUTF8"] = "1"

    step_results: list[dict[str, Any]] = []
    failed = False

    for step in steps:
        only_if_pass = bool(step.get("onlyIfPriorPass", False))
        name = str(step.get("name") or step.get("npm") or "step").strip()
        if only_if_pass and failed:
            npm_script = str(step.get("npm") or "").strip()
            label = f"npm run {npm_script}" if npm_script else name
            step_results.append(
                {
                    "scriptName": name,
                    "label": label,
                    "code": 0,
                    "skipped": True,
                    "output": "skipped (local checks failed)\n",
                }
            )
            continue
        res = _run_step(step, root, step_env)
        step_results.append(res)
        if res["code"] != 0:
            failed = True

    body_lines: list[str] = []
    indexed_steps: list[dict[str, Any]] = []
    current_line = 2  # Line 1 is `# tool=verify ...`

    for step in step_results:
        start_line = current_line
        raw_lines = step["output"].replace("\r\n", "\n").split("\n")
        if raw_lines and raw_lines[-1] == "":
            raw_lines.pop()
        status_line = (
            f"=== {step['label']}: skipped (local checks failed) ==="
            if step["skipped"]
            else f"=== {step['label']}: exit {step['code']} ==="
        )
        body_lines.append(f"=== {step['label']} ===")
        body_lines.extend(raw_lines)
        body_lines.append(status_line)
        body_lines.append("")

        end_line = start_line + len(raw_lines) + 1
        current_line = end_line + 2
        indexed_steps.append(
            {
                **step,
                "startLine": start_line,
                "endLine": end_line,
                "rawLines": raw_lines,
                "summary": "skipped (local checks failed)"
                if step["skipped"]
                else _pick_step_summary(raw_lines, step["code"]),
            }
        )

    exit_code = 1 if failed else 0
    status = "FAIL" if failed else "PASS"
    passed_count = sum(1 for s in indexed_steps if not s["skipped"] and s["code"] == 0)
    total_count = len(indexed_steps)

    record = _write_tool_out_file(
        root,
        tool_name="verify",
        status=status,
        exit_code=exit_code,
        content="\n".join(body_lines),
    )

    if verbose:
        sys.stdout.write("\n".join(body_lines) + "\n")

    print(
        f"[VERIFY-OUT] status={status} exit={exit_code} steps_passed={passed_count}/{total_count} "
        f"lines={record['totalLines']} bytes={record['totalBytes']} file={record['relPath']}"
    )
    for step in indexed_steps:
        tag = "SKIP" if step["skipped"] else ("PASS" if step["code"] == 0 else "FAIL")
        name_pad = step["scriptName"].ljust(18)
        rng = f"L{step['startLine']:04d}-L{step['endLine']:04d}"
        print(f"  [{tag}] {name_pad} exit={step['code']} {rng}  {step['summary']}")

    for step in indexed_steps:
        if not step["skipped"] and step["code"] != 0:
            preview = _extract_failure_preview(step["rawLines"], 6)
            if preview:
                print(f"  --- {step['scriptName']} failure preview ---")
                for rel_no, text in preview:
                    exact_line = step["startLine"] + (rel_no - 1)
                    print(f"    L{exact_line:04d}: {text}")

    inspect_cli = "npm run out --" if (root / "package.json").is_file() else "python scripts/out-view.py"
    fn = record["fileName"]
    print(f"inspect: {inspect_cli} errors {fn}  (one subcommand per call; also: sections, slice {fn} <from> [count], grep {fn} <regex>)")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Universal project verification runner (reads harness.json).")
    parser.add_argument("--repo-root", default="", help="Repository root path (default: parent of scripts/).")
    parser.add_argument("--verbose", action="store_true", help="Also print full combined step output.")
    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve() if args.repo_root else DEFAULT_ROOT
    verbose = args.verbose or os.environ.get("HARNESS_VERIFY_VERBOSE") == "1"
    return run_verification(root, verbose=verbose)


if __name__ == "__main__":
    raise SystemExit(main())
