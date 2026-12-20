#!/usr/bin/env python3
"""Cross-platform wrapper invoking the local Renmy CLI (test / validate)."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
PASSING_TEST_LINE_RE = re.compile(r"^\s*\[\d+/\d+\]\s*[✓✔]")
SETUP_NOISE_PREFIXES = (
    "  ✓ Reconciling schema",
    "  ✓ Loading standard schemas",
    "  ✓ Scanning custom",
    "  ✓ Saving schemas",
    "  ✓ Creating database",
    "  ✓ Auto-synced schema",
    "  ✓ Pro skips this",
    "  ✓ Database ready",
    "  ✓ Class registry built",
    "⏳ Preparing test environment",
)


def resolve_renmy() -> str:
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            candidate = Path(local_app_data) / "Programs" / "Renmy" / "renmy.exe"
            if candidate.exists():
                return str(candidate)
    return shutil.which("renmy") or "renmy"


def compact_renmy_test_output(raw_text: str) -> str:
    """Keep summary box & warnings on passing runs; omit per-test passing lines."""
    kept: list[str] = []
    for line in raw_text.splitlines():
        if PASSING_TEST_LINE_RE.match(line):
            continue
        stripped = line.rstrip()
        if any(stripped.startswith(p) for p in SETUP_NOISE_PREFIXES):
            continue
        if stripped.startswith(("╭", "╰", "│")) and ("renmy" in stripped.lower() or stripped.strip("╭╰─│ ") == ""):
            continue
        kept.append(line)
    # Collapse consecutive blank lines
    collapsed: list[str] = []
    for line in kept:
        if not line.strip() and (not collapsed or not collapsed[-1].strip()):
            continue
        collapsed.append(line)
    return "\n".join(collapsed).strip() + ("\n" if collapsed else "")


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    verbose = False
    args: list[str] = []
    for a in raw_args:
        if a == "--verbose":
            verbose = True
        else:
            args.append(a)

    if not args:
        sys.stderr.write("Usage: python scripts/run-renmy.py <subcommand> [--verbose] [args...]\n")
        return 2

    subcmd = args[0].lower()
    if subcmd == "test" and len(args) == 1:
        src_dir = ROOT / "src"
        has_apex = src_dir.is_dir() and any(src_dir.rglob("*.cls"))
        if not has_apex:
            sys.stdout.write("OK: No Apex files found in src/, skipping renmy test.\n")
            return 0

    cmd = [resolve_renmy(), *args]

    # Compact passing `renmy test` output by default (full details on FAIL or --verbose)
    if subcmd == "test" and not verbose and "--json" not in args and "--coverage" not in args:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        if proc.returncode == 0:
            sys.stdout.write(compact_renmy_test_output(combined))
        else:
            sys.stdout.write(combined)
        return proc.returncode

    proc = subprocess.run(cmd, cwd=str(ROOT))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
