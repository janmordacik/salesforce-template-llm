#!/usr/bin/env python3
"""Compact, changed-file-aware Salesforce Code Analyzer (PMD Apex) runner.

Why this wrapper exists:
  Raw `sf code-analyzer run --workspace src --view detail` scans every Apex file
  in `src/` and prints all Low (severity 4) findings as 8-line detail blocks
  (1,400+ lines / 60 KB), overflowing local-agent context and triggering
  compaction loops while burying the 1-2 blocking Moderate+ findings.

Modes:
  --changed   (default, used in `npm run verify` / `npm run analyze:apex`)
              Scans only changed/untracked `.cls` / `.trigger` files under `src/`
              relative to `master` + working tree. Exits 0 immediately when no
              Apex files changed.
  --full      Scans all of `src/` (used in `npm run analyze:apex:full` / milestone).
  --target    Scan explicit file(s) or folder(s) under `src/`.

Output:
  Violations are sorted by severity (`Critical -> High -> Moderate -> Low -> Info`),
  formatted compactly as 1 line per violation, and capped at `--max-items` (default 50)
  so stdout stays small and actionable. By default only blocking violations
  (`severity <= threshold`) are listed, with non-blocking counts summarized on 1 line;
  pass `--include-low` for Low/Info cleanup tasks.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402

DEFAULT_RULE_SELECTOR = "pmd:Apex:Recommended"
DEFAULT_THRESHOLD = 3
DEFAULT_MAX_ITEMS = 50
APEX_EXTS = (".cls", ".trigger")
SEVERITY_LABELS = {
    1: "Critical",
    2: "High",
    3: "Moderate",
    4: "Low",
    5: "Info",
}


def resolve_sf_bin() -> str:
    if os.name == "nt":
        found = shutil.which("sf.cmd") or shutil.which("sf.exe") or shutil.which("sf")
        return found or "sf.cmd"
    return shutil.which("sf") or "sf"


def _git_lines(root: Path, args: list[str]) -> list[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]


def current_branch(root: Path) -> str:
    lines = _git_lines(root, ["symbolic-ref", "--short", "HEAD"])
    return lines[0] if lines else ""


def collect_changed_apex_files(root: Path, base_ref: str = "master") -> list[str]:
    """Return existing changed/untracked `.cls` / `.trigger` paths under `src/`."""
    branch = current_branch(root)
    candidates: set[str] = set()
    if branch and branch != base_ref:
        candidates.update(_git_lines(root, ["diff", "--name-only", f"{base_ref}...HEAD"]))
    candidates.update(_git_lines(root, ["diff", "--name-only", "--cached"]))
    candidates.update(_git_lines(root, ["diff", "--name-only"]))
    candidates.update(_git_lines(root, ["ls-files", "--others", "--exclude-standard"]))

    apex_files: list[str] = []
    for rel in sorted(candidates):
        if not rel.startswith("src/"):
            continue
        low = rel.lower()
        if not any(low.endswith(ext) for ext in APEX_EXTS):
            continue
        if (root / rel).is_file():
            apex_files.append(rel)
    return apex_files


def _extract_location(violation: dict[str, Any]) -> tuple[str, int, int]:
    locs = violation.get("locations")
    if not isinstance(locs, list) or not locs:
        return ("<unknown>", 0, 0)
    idx = int(violation.get("primaryLocationIndex") or 0)
    if idx < 0 or idx >= len(locs):
        idx = 0
    loc = locs[idx] if isinstance(locs[idx], dict) else {}
    file_path = str(loc.get("file") or "<unknown>").replace("\\", "/")
    start_line = int(loc.get("startLine") or 0)
    start_col = int(loc.get("startColumn") or 0)
    return (file_path, start_line, start_col)


def format_violation_line(violation: dict[str, Any]) -> str:
    sev = int(violation.get("severity") or 5)
    label = SEVERITY_LABELS.get(sev, f"Sev{sev}")
    file_path, start_line, start_col = _extract_location(violation)
    loc_str = f"{file_path}:{start_line}:{start_col}" if start_col else f"{file_path}:{start_line}"
    rule = str(violation.get("rule") or "unknown")
    message = " ".join(str(violation.get("message") or "").split())
    return f"[{label}] {loc_str} {rule}: {message}"


def summarize_violations(
    violations: list[dict[str, Any]],
    *,
    threshold: int = DEFAULT_THRESHOLD,
    include_low: bool = False,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> tuple[list[str], int, dict[int, int]]:
    """Sort violations by severity and produce compact 1-line-per-finding output."""
    counts: dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    normalized: list[tuple[int, str, int, str, dict[str, Any]]] = []

    for v in violations:
        if not isinstance(v, dict):
            continue
        sev = int(v.get("severity") or 5)
        counts[sev] = counts.get(sev, 0) + 1
        file_path, start_line, _ = _extract_location(v)
        rule = str(v.get("rule") or "")
        normalized.append((sev, file_path, start_line, rule, v))

    normalized.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    blocking_count = sum(1 for item in normalized if item[0] <= threshold)
    non_blocking_count = len(normalized) - blocking_count

    display_pool = normalized if include_low else [item for item in normalized if item[0] <= threshold]
    cap = max(1, int(max_items))
    shown = display_pool[:cap]
    lines = [format_violation_line(item[4]) for item in shown]

    if len(display_pool) > cap:
        lines.append(
            f"... truncated: showing {cap} of {len(display_pool)} matching violation(s) "
            "(sorted by severity; fix top items first or pass --max-items)."
        )

    low_hint = "" if include_low or non_blocking_count == 0 else "; pass --include-low to list"
    lines.append(
        f"[analyze-apex] Summary: {blocking_count} blocking "
        f"(Critical={counts.get(1, 0)}, High={counts.get(2, 0)}, Moderate={counts.get(3, 0)}), "
        f"{non_blocking_count} non-blocking "
        f"(Low={counts.get(4, 0)}, Info={counts.get(5, 0)}{low_hint})."
    )
    return lines, blocking_count, counts


def build_sf_analyzer_cmd(
    *,
    targets: list[str],
    output_file: Path,
    rule_selector: str = DEFAULT_RULE_SELECTOR,
    threshold: int = DEFAULT_THRESHOLD,
) -> list[str]:
    cmd = [
        resolve_sf_bin(),
        "code-analyzer",
        "run",
        "--workspace",
        "src",
        "--rule-selector",
        rule_selector,
        "--severity-threshold",
        str(threshold),
        "--output-file",
        str(output_file),
    ]
    for target in targets:
        cmd.extend(["--target", target])
    return cmd


def run_analysis(
    *,
    root: Path = ROOT,
    targets: list[str],
    scope_label: str,
    rule_selector: str = DEFAULT_RULE_SELECTOR,
    threshold: int = DEFAULT_THRESHOLD,
    include_low: bool = False,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> int:
    print(f"[analyze-apex] Scope: {scope_label}")
    with tempfile.TemporaryDirectory(prefix="sfca-apex-") as tmp:
        out_json = Path(tmp) / "results.json"
        cmd = build_sf_analyzer_cmd(
            targets=targets,
            output_file=out_json,
            rule_selector=rule_selector,
            threshold=threshold,
        )
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if not out_json.is_file():
            err_tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-25:])
            print(f"[analyze-apex] ERROR: sf code-analyzer did not produce JSON output (exit {proc.returncode}).", file=sys.stderr)
            if err_tail:
                print(err_tail, file=sys.stderr)
            return proc.returncode or 1

        try:
            data = json.loads(out_json.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[analyze-apex] ERROR: failed to parse JSON output: {exc}", file=sys.stderr)
            return 1

    violations = data.get("violations")
    if not isinstance(violations, list):
        violations = []

    lines, blocking_count, _counts = summarize_violations(
        violations,
        threshold=threshold,
        include_low=include_low,
        max_items=max_items,
    )
    for line in lines:
        print(line)

    return 3 if blocking_count > 0 else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compact Salesforce Code Analyzer (PMD Apex) wrapper.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--changed", action="store_true", help="Analyze only changed/untracked Apex files under src/ (default)")
    mode_group.add_argument("--full", action="store_true", help="Analyze all Apex files under src/")
    parser.add_argument("--target", action="append", default=[], help="Explicit file/folder target(s) under src/ (overrides --changed)")
    parser.add_argument("--base", default="", help="Base git ref for --changed detection (default: active integration branch / master)")
    parser.add_argument("--rule-selector", default=DEFAULT_RULE_SELECTOR, help=f"Code Analyzer rule selector (default: {DEFAULT_RULE_SELECTOR})")
    parser.add_argument("--severity-threshold", type=int, default=DEFAULT_THRESHOLD, help=f"Blocking severity threshold 1-5 (default: {DEFAULT_THRESHOLD})")
    parser.add_argument("--include-low", action="store_true", help="Also list non-blocking Low/Info violations (sorted after blocking items)")
    parser.add_argument("--max-items", type=int, default=DEFAULT_MAX_ITEMS, help=f"Max violation lines to display (default: {DEFAULT_MAX_ITEMS})")
    args = parser.parse_args(argv)
    base_ref = hc.resolve_default_base_branch(ROOT, args.base)

    if args.target:
        targets = [t.replace("\\", "/") for t in args.target]
        scope_label = f"explicit ({len(targets)} target(s): {', '.join(targets[:5])}{'...' if len(targets) > 5 else ''})"
    elif args.full:
        targets = []
        scope_label = "full (src/)"
    else:
        targets = collect_changed_apex_files(ROOT, base_ref=base_ref)
        if not targets:
            print("OK: No changed Apex files to analyze.")
            return 0
        scope_label = f"changed ({len(targets)} file(s): {', '.join(Path(t).name for t in targets[:6])}{'...' if len(targets) > 6 else ''})"

    return run_analysis(
        root=ROOT,
        targets=targets,
        scope_label=scope_label,
        rule_selector=args.rule_selector,
        threshold=args.severity_threshold,
        include_low=args.include_low,
        max_items=args.max_items,
    )


if __name__ == "__main__":
    raise SystemExit(main())
