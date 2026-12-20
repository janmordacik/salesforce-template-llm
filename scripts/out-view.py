#!/usr/bin/env python3
"""Bounded, read-only inspector for spilled tool outputs in `.tool-out/*.out`.

Enforces a hard ceiling on output lines (default 25, max 40) and characters per line (300)
so local agents can inspect large verification/test logs surgically without flooding context.

Subcommands:
  find [pattern] [-n N]                      List `.out` files newest-first
  head <file> [-n N]                         First N lines
  tail <file> [-n N]                         Last N lines
  slice <file> <start> [count]               Window starting at 1-based line <start>
  grep <file> <regex> [-i] [-C K] [--offset] Regex search with optional context & paging
  sections <file> [-n N]                     Structural index (verify gates, Jest/Apex suites)
  errors <file> [-C K] [--offset] [-n N]     Pre-tuned failure/error filter
  stats <file> [regex]                       Line/byte/error counts (optional regex count)

File selector accepts a `.tool-out` filename, `.tool-out/<name>`, `latest`, or `latest:<prefix>`.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LIMIT = 25
MAX_LIMIT = 40
MAX_CONTEXT = 5
MAX_LINE_CHARS = 300

VERIFY_SECTION_START_RE = re.compile(r"^===\s+(npm run [^\s=]+)\s+===$")
VERIFY_SECTION_END_RE = re.compile(r"^===\s+(npm run [^\s=]+):\s+(exit\s+\d+|skipped[^=]*)\s+===$")
SUITE_HEADER_RE = re.compile(r"^\s*(PASS|FAIL)\s+(\S+\.(?:test\.js|cls)\b.*)$")
ERROR_FILTER_RE = re.compile(
    r"(?:\bFAIL\b|\bERROR\b(?=:|\s+TS\d+|\s*\[|\s+in\b)|^ERROR\b|\b[A-Za-z]*Error:|AssertionError|\bAssertion\s+Failed\b"
    r"|\b[A-Za-z]*Exception\b:|Exception\s+thrown|error\s+TS\d+|\bexit\s+[1-9]\d*\b"
    r"|^\s*●\s|^\s*[×✕]\s+|✗|✖|\bTests:\s+[1-9]\d*\s+failed\b|\bSeverity\b|FAILED|ThresholdExceeded"
    r"|^\s*Expected:|^\s*Received:|^\s*at\s+\S+:\d+:\d+|^\s*Class\.[A-Za-z0-9_.]+\s*:\s*line\s+\d+)",
    re.IGNORECASE,
)
ERROR_NOISE_RE = re.compile(
    r"(?:^\s*at\s+.*(?:node_modules|internal)[/\\]|^\s*[√✓]\s+|^\s*\d+\s*\|\s*//)",
    re.IGNORECASE,
)


def is_error_line(line: str) -> bool:
    if not line.strip() or ERROR_NOISE_RE.search(line):
        return False
    return bool(ERROR_FILTER_RE.search(line))


def get_out_dir(repo_root: Path | None = None) -> Path:
    override = os.environ.get("HARNESS_TOOL_OUT_DIR", "").strip()
    if override:
        return Path(override).resolve()
    base = repo_root.resolve() if repo_root else ROOT
    return (base / ".tool-out").resolve()


def clamp_limit(raw: int | None) -> tuple[int, bool]:
    if raw is None:
        return DEFAULT_LIMIT, False
    if raw < 1:
        return 1, True
    if raw > MAX_LIMIT:
        return MAX_LIMIT, True
    return raw, False


def clamp_context(raw: int | None, default: int = 0) -> int:
    val = default if raw is None else raw
    return max(0, min(MAX_CONTEXT, val))


def format_line(line_no: int, text: str) -> str:
    clean = text.rstrip("\r\n")
    if len(clean) > MAX_LINE_CHARS:
        extra = len(clean) - MAX_LINE_CHARS
        clean = f"{clean[:MAX_LINE_CHARS]}... [+{extra} chars]"
    return f"L{line_no:04d}: {clean}"


def list_out_files(out_dir: Path) -> list[Path]:
    if not out_dir.is_dir():
        return []
    files = [p for p in out_dir.iterdir() if p.is_file() and p.suffix == ".out"]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return files


def resolve_out_file(selector: str, out_dir: Path) -> Path:
    raw = (selector or "").strip()
    if not raw:
        raise ValueError("Missing file argument. Run `npm run out -- find` to list available files.")

    if raw == "latest" or raw.startswith("latest:"):
        prefix = raw.partition(":")[2].strip().lower()
        files = list_out_files(out_dir)
        if prefix:
            files = [p for p in files if p.name.lower().startswith(f"{prefix}-") or p.name.lower().startswith(prefix)]
        if not files:
            hint = f" matching '{prefix}'" if prefix else ""
            raise FileNotFoundError(f"No .out files found in .tool-out/{hint}.")
        return files[0]

    normalized = raw.replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith(".tool-out/"):
        normalized = normalized[len(".tool-out/"):]

    if "/" in normalized or "\\" in normalized or ".." in normalized or Path(raw).is_absolute():
        raise ValueError(
            f"Refusing path '{selector}': only filenames inside `.tool-out/` are permitted (no path traversal)."
        )
    if not normalized.endswith(".out"):
        raise ValueError(f"Refusing '{selector}': only `.out` files inside `.tool-out/` can be inspected.")

    candidate = (out_dir / normalized).resolve()
    if candidate.parent != out_dir.resolve():
        raise ValueError(f"Refusing path '{selector}': resolved outside `.tool-out/`.")
    if not candidate.is_file():
        raise FileNotFoundError(f"File not found in .tool-out/: {normalized}")
    return candidate


def read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def first_header_line(path: Path) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            return fh.readline().strip()
    except OSError:
        return ""


def cmd_find(args: argparse.Namespace, out_dir: Path) -> int:
    limit, clamped = clamp_limit(args.limit)
    files = list_out_files(out_dir)
    pattern = (args.pattern or "").strip()
    if pattern:
        low = pattern.lower()
        files = [
            p for p in files
            if fnmatch.fnmatch(p.name.lower(), low) or low in p.name.lower()
        ]
    total = len(files)
    shown = files[:limit]
    if not shown:
        print(f"No .out files in .tool-out/{f' matching {pattern!r}' if pattern else ''}.")
        return 0
    for path in shown:
        stat = path.stat()
        header = first_header_line(path)
        meta = header[2:].strip() if header.startswith("# ") else f"bytes={stat.st_size}"
        print(f"{path.name}  ({stat.st_size} B)  {meta}")
    note = " [clamped to max 40 lines]" if clamped else ""
    print(f"-- showing {len(shown)} of {total} file(s) in .tool-out/{note} --")
    return 0


def cmd_head(args: argparse.Namespace, out_dir: Path) -> int:
    path = resolve_out_file(args.file, out_dir)
    limit, clamped = clamp_limit(args.limit)
    lines = read_lines(path)
    total = len(lines)
    end = min(total, limit)
    for idx in range(end):
        print(format_line(idx + 1, lines[idx]))
    note = " [clamped to max 40 lines]" if clamped else ""
    print(f"-- {path.name}: showing L0001-L{end:04d} of {total} lines{note} --")
    return 0


def cmd_tail(args: argparse.Namespace, out_dir: Path) -> int:
    path = resolve_out_file(args.file, out_dir)
    limit, clamped = clamp_limit(args.limit)
    lines = read_lines(path)
    total = len(lines)
    start_idx = max(0, total - limit)
    for idx in range(start_idx, total):
        print(format_line(idx + 1, lines[idx]))
    note = " [clamped to max 40 lines]" if clamped else ""
    start_no = start_idx + 1 if total else 0
    print(f"-- {path.name}: showing L{start_no:04d}-L{total:04d} of {total} lines{note} --")
    return 0


def cmd_slice(args: argparse.Namespace, out_dir: Path) -> int:
    path = resolve_out_file(args.file, out_dir)
    limit, clamped = clamp_limit(args.count)
    lines = read_lines(path)
    total = len(lines)
    start = max(1, int(args.start))
    if start > total:
        print(f"-- {path.name}: start line {start} exceeds total {total} lines --")
        return 0
    end = min(total, start + limit - 1)
    for line_no in range(start, end + 1):
        print(format_line(line_no, lines[line_no - 1]))
    note = " [clamped to max 40 lines]" if clamped else ""
    more = f" (next: slice {path.name} {end + 1} {limit})" if end < total else ""
    print(f"-- {path.name}: showing L{start:04d}-L{end:04d} of {total} lines{note}{more} --")
    return 0


def _emit_matched_lines(
    *,
    path: Path,
    lines: list[str],
    match_indices: list[int],
    context: int,
    offset: int,
    limit: int,
    clamped: bool,
    label: str,
) -> int:
    total_matches = len(match_indices)
    if total_matches == 0:
        print(f"-- {path.name}: 0 matches for {label} (total {len(lines)} lines) --")
        return 0

    start_match = max(0, offset)
    if start_match >= total_matches:
        print(f"-- {path.name}: offset {start_match} >= {total_matches} total matches --")
        return 0

    emitted_lines: list[tuple[int, str, bool]] = []
    seen_line_idx: set[int] = set()
    matches_consumed = 0
    truncated_by_budget = False

    for m_idx in match_indices[start_match:]:
        lo = max(0, m_idx - context)
        hi = min(len(lines) - 1, m_idx + context)
        block = [i for i in range(lo, hi + 1) if i not in seen_line_idx]
        if not block:
            matches_consumed += 1
            continue
        if len(emitted_lines) + len(block) > limit:
            if not emitted_lines:
                # Always emit at least the matched line itself.
                emitted_lines.append((m_idx, lines[m_idx], True))
                seen_line_idx.add(m_idx)
                matches_consumed += 1
            truncated_by_budget = True
            break
        for i in block:
            emitted_lines.append((i, lines[i], i == m_idx))
            seen_line_idx.add(i)
        matches_consumed += 1
        if len(emitted_lines) >= limit:
            if start_match + matches_consumed < total_matches:
                truncated_by_budget = True
            break

    prev_idx: int | None = None
    for idx, text, is_match in emitted_lines:
        if prev_idx is not None and idx > prev_idx + 1:
            print("  ...")
        marker = ">" if is_match else " "
        print(f"{marker} {format_line(idx + 1, text)}")
        prev_idx = idx

    next_offset = start_match + matches_consumed
    note = " [clamped to max 40 lines]" if clamped else ""
    more = f" (next: --offset {next_offset})" if next_offset < total_matches else ""
    budget_note = " [line budget reached]" if truncated_by_budget else ""
    print(
        f"-- {path.name}: {len(emitted_lines)} line(s) from matches "
        f"{start_match + 1}-{next_offset} of {total_matches}{note}{budget_note}{more} --"
    )
    return 0


def cmd_grep(args: argparse.Namespace, out_dir: Path) -> int:
    path = resolve_out_file(args.file, out_dir)
    limit, clamped = clamp_limit(args.limit)
    context = clamp_context(args.context, default=0)
    flags = re.IGNORECASE if args.ignore_case else 0
    try:
        regex = re.compile(args.pattern, flags)
    except re.error as exc:
        raise ValueError(f"Invalid regex '{args.pattern}': {exc}") from exc

    lines = read_lines(path)
    # Skip line 0 (# tool=... header) only if it is purely our synthetic header unless explicitly matched
    match_indices = [i for i, line in enumerate(lines) if regex.search(line)]
    return _emit_matched_lines(
        path=path,
        lines=lines,
        match_indices=match_indices,
        context=context,
        offset=max(0, int(args.offset or 0)),
        limit=limit,
        clamped=clamped,
        label=f"/{args.pattern}/",
    )


def cmd_errors(args: argparse.Namespace, out_dir: Path) -> int:
    path = resolve_out_file(args.file, out_dir)
    limit, clamped = clamp_limit(args.limit)
    context = clamp_context(args.context, default=1)
    lines = read_lines(path)
    match_indices = [
        i for i, line in enumerate(lines)
        if i > 0 and is_error_line(line)
    ]
    return _emit_matched_lines(
        path=path,
        lines=lines,
        match_indices=match_indices,
        context=context,
        offset=max(0, int(args.offset or 0)),
        limit=limit,
        clamped=clamped,
        label="errors",
    )


def cmd_sections(args: argparse.Namespace, out_dir: Path) -> int:
    path = resolve_out_file(args.file, out_dir)
    limit, clamped = clamp_limit(args.limit)
    lines = read_lines(path)
    sections: list[str] = []

    current_name: str | None = None
    current_start = 0
    for idx, line in enumerate(lines, 1):
        m_start = VERIFY_SECTION_START_RE.match(line)
        if m_start:
            current_name = m_start.group(1)
            current_start = idx
            continue
        m_end = VERIFY_SECTION_END_RE.match(line)
        if m_end and current_name == m_end.group(1):
            outcome = m_end.group(2)
            tag = "PASS" if outcome == "exit 0" else ("SKIP" if outcome.startswith("skipped") else "FAIL")
            sections.append(f"[{tag}] {current_name:<26} L{current_start:04d}-L{idx:04d}  ({outcome})")
            current_name = None
            continue
        m_suite = SUITE_HEADER_RE.match(line)
        if m_suite:
            sections.append(f"[{m_suite.group(1)}] suite L{idx:04d}  {m_suite.group(2)[:120]}")

    if not sections:
        print(f"-- {path.name}: no named sections detected ({len(lines)} lines). Use head/tail/grep/errors. --")
        return 0

    shown = sections[:limit]
    for item in shown:
        print(item)
    note = " [clamped to max 40 lines]" if clamped else ""
    print(f"-- {path.name}: showing {len(shown)} of {len(sections)} section(s){note} --")
    return 0


def cmd_stats(args: argparse.Namespace, out_dir: Path) -> int:
    path = resolve_out_file(args.file, out_dir)
    lines = read_lines(path)
    header = lines[0] if lines and lines[0].startswith("# ") else "(no header)"
    error_count = sum(1 for i, line in enumerate(lines) if i > 0 and is_error_line(line))
    print(f"file:   {path.name}")
    print(f"bytes:  {path.stat().st_size}")
    print(f"lines:  {len(lines)}")
    print(f"header: {header}")
    print(f"errors: {error_count} matching line(s)")
    if args.pattern:
        try:
            regex = re.compile(args.pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid regex '{args.pattern}': {exc}") from exc
        pat_count = sum(1 for line in lines if regex.search(line))
        print(f"pattern /{args.pattern}/i: {pat_count} matching line(s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="out-view.py",
        description="Bounded read-only inspector for `.tool-out/*.out` files (default 25, hard max 40 lines).",
    )
    parser.add_argument("--repo-root", type=Path, default=None, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)

    p_find = sub.add_parser("find", aliases=["list"], help="List `.out` files in `.tool-out/` newest-first.")
    p_find.add_argument("pattern", nargs="?", default="", help="Optional substring or glob filter.")
    p_find.add_argument("-n", "--limit", type=int, default=None, help=f"Max files to list (max {MAX_LIMIT}).")
    p_find.set_defaults(func=cmd_find)

    p_head = sub.add_parser("head", help="Show first N lines.")
    p_head.add_argument("file", help="Filename in `.tool-out/`, `latest`, or `latest:<prefix>`.")
    p_head.add_argument("-n", "--limit", type=int, default=None, help=f"Number of lines (default {DEFAULT_LIMIT}, max {MAX_LIMIT}).")
    p_head.set_defaults(func=cmd_head)

    p_tail = sub.add_parser("tail", help="Show last N lines.")
    p_tail.add_argument("file", help="Filename in `.tool-out/`, `latest`, or `latest:<prefix>`.")
    p_tail.add_argument("-n", "--limit", type=int, default=None, help=f"Number of lines (default {DEFAULT_LIMIT}, max {MAX_LIMIT}).")
    p_tail.set_defaults(func=cmd_tail)

    p_slice = sub.add_parser("slice", help="Show a line window starting at 1-based line <start>.")
    p_slice.add_argument("file", help="Filename in `.tool-out/`, `latest`, or `latest:<prefix>`.")
    p_slice.add_argument("start", type=int, help="1-based starting line number.")
    p_slice.add_argument("count", nargs="?", type=int, default=None, help=f"Line count (default {DEFAULT_LIMIT}, max {MAX_LIMIT}).")
    p_slice.set_defaults(func=cmd_slice)

    p_grep = sub.add_parser("grep", help="Search lines by regex with optional context and paging.")
    p_grep.add_argument("file", help="Filename in `.tool-out/`, `latest`, or `latest:<prefix>`.")
    p_grep.add_argument("pattern", help="Regular expression to search for.")
    p_grep.add_argument("-i", "--ignore-case", action="store_true", help="Case-insensitive match.")
    p_grep.add_argument("-C", "--context", type=int, default=0, help=f"Lines before/after each match (max {MAX_CONTEXT}).")
    p_grep.add_argument("--offset", type=int, default=0, help="Skip first M matches for paging.")
    p_grep.add_argument("-n", "--limit", type=int, default=None, help=f"Max output lines (default {DEFAULT_LIMIT}, max {MAX_LIMIT}).")
    p_grep.set_defaults(func=cmd_grep)

    p_sections = sub.add_parser("sections", help="Show structural sections (verify gates, Jest/Apex suites).")
    p_sections.add_argument("file", help="Filename in `.tool-out/`, `latest`, or `latest:<prefix>`.")
    p_sections.add_argument("-n", "--limit", type=int, default=None, help=f"Max sections (default {DEFAULT_LIMIT}, max {MAX_LIMIT}).")
    p_sections.set_defaults(func=cmd_sections)

    p_errors = sub.add_parser("errors", help="Show failure/error lines with 1 line of context.")
    p_errors.add_argument("file", help="Filename in `.tool-out/`, `latest`, or `latest:<prefix>`.")
    p_errors.add_argument("-C", "--context", type=int, default=1, help=f"Context lines (default 1, max {MAX_CONTEXT}).")
    p_errors.add_argument("--offset", type=int, default=0, help="Skip first M matches for paging.")
    p_errors.add_argument("-n", "--limit", type=int, default=None, help=f"Max output lines (default {DEFAULT_LIMIT}, max {MAX_LIMIT}).")
    p_errors.set_defaults(func=cmd_errors)

    p_stats = sub.add_parser("stats", help="Show line/byte/error counts for a `.out` file.")
    p_stats.add_argument("file", help="Filename in `.tool-out/`, `latest`, or `latest:<prefix>`.")
    p_stats.add_argument("pattern", nargs="?", default="", help="Optional regex to count matches for.")
    p_stats.set_defaults(func=cmd_stats)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    out_dir = get_out_dir(args.repo_root)
    try:
        return args.func(args, out_dir)
    except (ValueError, FileNotFoundError) as exc:
        print(f"[out-view ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
