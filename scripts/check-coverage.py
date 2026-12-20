#!/usr/bin/env python3
"""Local Salesforce-style code coverage reporter & optional gate (Apex via Renmy + LWC via Jest).

Usage:
  python scripts/check-coverage.py                 # report Apex + LWC coverage
  python scripts/check-coverage.py --min-apex 75 --min-lwc 75
  python scripts/check-coverage.py --changed --min-changed 75
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402


def changed_prod_files(base_ref: str) -> set[str]:
    files: set[str] = set()
    for args in (
        ["git", "diff", "--name-only", f"{base_ref}...HEAD"],
        ["git", "diff", "--name-only"],
        ["git", "diff", "--cached", "--name-only"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ):
        proc = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                rel = line.strip().replace("\\", "/")
                if rel:
                    files.add(rel)
    return files


def run_apex_coverage() -> tuple[int, list[dict[str, Any]], float]:
    proc = subprocess.run(
        [sys.executable, "scripts/run-renmy.py", "test", "--coverage", "--coverage-output", "json", "--quiet"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + "\n" + proc.stderr + "\n")
        return proc.returncode, [], 0.0

    idx = proc.stdout.find("{")
    if idx < 0:
        sys.stderr.write("ERROR: Could not parse Renmy JSON coverage output.\n")
        return 1, [], 0.0

    data = json.loads(proc.stdout[idx:])
    file_map = data.get("files") if isinstance(data.get("files"), dict) else data
    rows: list[dict[str, Any]] = []
    tot_lines = 0
    cov_lines = 0

    for raw_fp, info in sorted(file_map.items()):
        if not isinstance(info, dict):
            continue
        try:
            rel = Path(raw_fp).resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = raw_fp.replace("\\", "/")
        if not rel.startswith("src/") or rel.endswith("Test.cls"):
            continue
        tl = int(info.get("totalLines") or 0)
        cl = int(info.get("coveredLines") or 0)
        if tl == 0:
            continue
        tot_lines += tl
        cov_lines += cl
        uncovered_methods: list[str] = []
        for cls_info in (info.get("classes") or {}).values():
            if not isinstance(cls_info, dict):
                continue
            for m_name, m_info in (cls_info.get("methods") or {}).items():
                if isinstance(m_info, dict) and int(m_info.get("executionCount") or 0) == 0:
                    uncovered_methods.append(m_name)
        pct = float(info.get("linePercent") if info.get("linePercent") is not None else (cl / tl * 100.0))
        rows.append(
            {
                "rel": rel,
                "name": Path(rel).name,
                "covered": cl,
                "total": tl,
                "pct": pct,
                "uncovered_methods": sorted(set(uncovered_methods)),
            }
        )

    overall = (cov_lines / tot_lines * 100.0) if tot_lines else 100.0
    return 0, rows, overall


def _safe_pct(metric: dict[str, Any] | None, *, empty_default: float = 100.0) -> float:
    """Parse an Istanbul coverage percentage, handling `'Unknown'` when total == 0."""
    if not isinstance(metric, dict):
        return 0.0
    raw = metric.get("pct", 0.0)
    if isinstance(raw, (int, float)):
        return float(raw)
    try:
        return float(raw)
    except (TypeError, ValueError):
        total = metric.get("total", 0)
        return empty_default if total == 0 else 0.0


def run_lwc_coverage() -> tuple[int, dict[str, dict[str, Any]], dict[str, float]]:
    npm_cmd = "npm.cmd" if sys.platform == "win32" else "npm"
    proc = subprocess.run(
        [
            npm_cmd,
            "test",
            "--",
            "--coverage",
            "--coverageReporters=json-summary",
            "--coverageReporters=text-summary",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + "\n" + proc.stderr + "\n")
        return proc.returncode, {}, {}

    summary_path = ROOT / "coverage" / "coverage-summary.json"
    if not summary_path.exists():
        return 0, {}, {"lines": 100.0, "functions": 100.0, "branches": 100.0, "statements": 100.0}

    raw = json.loads(summary_path.read_text(encoding="utf-8"))
    total_block = raw.get("total") or {}
    totals = {
        k: _safe_pct(total_block.get(k))
        for k in ("statements", "branches", "functions", "lines")
    }
    by_rel: dict[str, dict[str, Any]] = {}
    for fp, metrics in raw.items():
        if fp == "total" or not isinstance(metrics, dict):
            continue
        try:
            rel = Path(fp).resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = fp.replace("\\", "/")
        by_rel[rel] = metrics
    return 0, by_rel, totals


def main() -> int:
    parser = argparse.ArgumentParser(description="Salesforce-style local Apex & LWC coverage report/gate.")
    parser.add_argument("--min-apex", type=float, default=0.0, help="Minimum overall Apex line coverage %%.")
    parser.add_argument("--min-lwc", type=float, default=0.0, help="Minimum overall LWC line coverage %%.")
    parser.add_argument("--changed", action="store_true", help="Enforce --min-changed on prod files changed vs --base.")
    parser.add_argument("--min-changed", type=float, default=75.0, help="Minimum line %% for changed prod files.")
    parser.add_argument("--base", default="", help="Git base ref for --changed (default: active integration branch / master).")
    args = parser.parse_args()
    base_ref = hc.resolve_default_base_branch(ROOT, args.base)

    rc_a, apex_rows, apex_pct = run_apex_coverage()
    if rc_a != 0:
        return rc_a
    rc_l, lwc_files, lwc_totals = run_lwc_coverage()
    if rc_l != 0:
        return rc_l

    print("=== Apex Production Coverage (Renmy) ===")
    for row in apex_rows:
        uncov = f"  [0x: {', '.join(row['uncovered_methods'])}]" if row["uncovered_methods"] else ""
        print(f"  {row['name']:30s} {row['covered']:3d}/{row['total']:3d} ({row['pct']:5.1f}%){uncov}")
    print(f"  TOTAL APEX: {apex_pct:.1f}% (Salesforce org deploy gate: 75.0%)\n")

    print("=== LWC Production Coverage (Jest) ===")
    for rel, metrics in sorted(lwc_files.items()):
        lp = _safe_pct(metrics.get("lines"))
        fp = _safe_pct(metrics.get("functions"))
        bp = _safe_pct(metrics.get("branches"))
        print(f"  {Path(rel).name:30s} lines={lp:5.1f}%  funcs={fp:5.1f}%  branches={bp:5.1f}%")
    print(
        f"  TOTAL LWC: lines={lwc_totals.get('lines', 0.0):.1f}%  "
        f"funcs={lwc_totals.get('functions', 0.0):.1f}%  "
        f"branches={lwc_totals.get('branches', 0.0):.1f}%"
    )

    failures: list[str] = []
    if args.min_apex > 0 and apex_pct < args.min_apex:
        failures.append(f"Apex overall coverage {apex_pct:.1f}% < {args.min_apex:.1f}%")
    if args.min_lwc > 0 and lwc_totals.get("lines", 0.0) < args.min_lwc:
        failures.append(f"LWC overall coverage {lwc_totals.get('lines', 0.0):.1f}% < {args.min_lwc:.1f}%")

    if args.changed:
        changed = changed_prod_files(base_ref)
        apex_by_rel = {r["rel"]: r for r in apex_rows}
        for rel in sorted(changed):
            if rel in apex_by_rel and apex_by_rel[rel]["pct"] < args.min_changed:
                failures.append(
                    f"Changed Apex {rel}: {apex_by_rel[rel]['pct']:.1f}% < {args.min_changed:.1f}%"
                )
            if rel in lwc_files:
                lp = _safe_pct(lwc_files[rel].get("lines"))
                if lp < args.min_changed:
                    failures.append(f"Changed LWC {rel}: {lp:.1f}% < {args.min_changed:.1f}%")

    if failures:
        print("\nCOVERAGE GATE FAILED:")
        for f in failures:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
