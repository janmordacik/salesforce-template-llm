#!/usr/bin/env python3
"""Deterministic task token/speed tracker for STATS.md from Qwen Code usage logs."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
STATS_FILE = ROOT / "ops" / "STATS.md"
TIMER_FILE = ROOT / ".qwen" / "tmp" / "task-stats-timer.json"

TASKS_START = "<!-- STATS:TASKS:START -->"
TASKS_END = "<!-- STATS:TASKS:END -->"
TOTALS_START = "<!-- STATS:TOTALS:START -->"
TOTALS_END = "<!-- STATS:TOTALS:END -->"
PRICING_START = "<!-- STATS:PRICING:START -->"
PRICING_END = "<!-- STATS:PRICING:END -->"

TASK_COMMIT_RE = re.compile(r"task\((\d{14})\)")


def parse_iso(ts: str) -> datetime:
    cleaned = ts.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_duration(sec: float) -> str:
    total = int(round(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s" if m else f"{s}s"


def workspace_slug(path: Path) -> str:
    raw = str(path.resolve()).lower()
    return re.sub(r"[^a-z0-9]", "-", raw)


def qwen_homes() -> list[Path]:
    candidates = [Path.home() / ".qwen", ROOT / ".qwen-home"]
    return [p for p in candidates if p.exists()]


def project_session_ids() -> set[str]:
    slug = workspace_slug(ROOT)
    sids: set[str] = set()
    for home in qwen_homes():
        chats_dir = home / "projects" / slug / "chats"
        if chats_dir.exists():
            sids.update(f.stem for f in chats_dir.glob("*.jsonl"))
    return sids


def load_usage_events() -> list[dict]:
    sids = project_session_ids()
    seen: dict[str, dict] = {}
    for home in qwen_homes():
        usage_dir = home / "usage"
        if not usage_dir.exists():
            continue
        for file in sorted(usage_dir.glob("token-usage-*.jsonl")):
            for line in file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if sids and row.get("sessionId") not in sids:
                    continue
                seen[row.get("id", f"{row.get('timestamp')}-{len(seen)}")] = row
    return sorted(seen.values(), key=lambda r: r.get("timestamp", ""))


def aggregate_events(events: list[dict], start: datetime, end: datetime) -> dict:
    matched = [e for e in events if start < parse_iso(e["timestamp"]) <= end]
    inp = sum(int(e.get("inputTokens", 0)) for e in matched)
    cac = sum(int(e.get("cachedTokens", 0)) for e in matched)
    out = sum(int(e.get("outputTokens", 0)) for e in matched)
    thk = sum(int(e.get("thoughtsTokens", 0)) for e in matched)
    dur_s = sum(float(e.get("apiDurationMs", 0)) for e in matched) / 1000.0
    models = sorted({str(e.get("model", "?")) for e in matched})
    model_str = ", ".join(models) if models else "—"
    return {
        "calls": len(matched),
        "model": model_str,
        "api_sec": dur_s,
        "input": inp,
        "cached": cac,
        "uncached": max(0, inp - cac),
        "output": out,
        "thoughts": thk,
        "tps": (out / dur_s) if dur_s > 0 else 0.0,
        "start": start,
        "end": end,
    }


def extract_block(text: str, start_marker: str, end_marker: str) -> str:
    s = text.index(start_marker) + len(start_marker)
    e = text.index(end_marker)
    return text[s:e].strip()


def replace_block(text: str, start_marker: str, end_marker: str, body: str) -> str:
    s = text.index(start_marker) + len(start_marker)
    e = text.index(end_marker)
    return text[:s] + "\n" + body.strip() + "\n" + text[e:]


def parse_markdown_rows(block: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in block.splitlines():
        s = line.strip()
        if not s.startswith("|") or set(s.replace("|", "").replace("-", "").replace(":", "").strip()) == set():
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        rows.append(cells)
    return rows[1:] if len(rows) > 1 else []


def parse_existing_tasks(text: str) -> list[dict]:
    rows = parse_markdown_rows(extract_block(text, TASKS_START, TASKS_END))
    out: list[dict] = []
    for c in rows:
        if len(c) < 9 or c[0] in ("—", "(none yet)"):
            continue
        out.append({"task": c[0], "cells": c})
    return out


def format_task_row(task_id: str, agg: dict) -> list[str]:
    cache_pct = (agg["cached"] / agg["input"] * 100.0) if agg["input"] else 0.0
    model_short = agg["model"].split("/")[-1]
    return [
        task_id,
        f"`{model_short}`" if agg["calls"] else "—",
        str(agg["calls"]),
        fmt_duration(agg["api_sec"]),
        f"{agg['input']:,}",
        f"{agg['cached']:,} ({cache_pct:.1f}%)",
        f"{agg['output']:,} ({agg['thoughts']:,})",
        f"{agg['tps']:.1f}" if agg["calls"] else "—",
        f"`{fmt_utc(agg['start'])}` → `{fmt_utc(agg['end'])}`",
    ]


def render_table(headers: list[str], rows: list[list[str]], align: list[str]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(align) + " |",
    ]
    for r in rows:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def parse_int_prefix(cell: str) -> int:
    m = re.search(r"[\d,]+", cell)
    return int(m.group(0).replace(",", "")) if m else 0


def parse_paren_int(cell: str) -> int:
    m = re.search(r"\(([\d,]+)\)", cell)
    return int(m.group(1).replace(",", "")) if m else 0


def parse_duration_sec(cell: str) -> float:
    h = re.search(r"(\d+)h", cell)
    m = re.search(r"(\d+)m", cell)
    s = re.search(r"(\d+)s", cell)
    return (int(h.group(1)) * 3600 if h else 0) + (int(m.group(1)) * 60 if m else 0) + (int(s.group(1)) if s else 0)


def sum_task_rows(rows: list[list[str]]) -> dict:
    calls = sum(parse_int_prefix(r[2]) for r in rows)
    dur_s = sum(parse_duration_sec(r[3]) for r in rows)
    inp = sum(parse_int_prefix(r[4]) for r in rows)
    cac = sum(parse_int_prefix(r[5]) for r in rows)
    out = sum(parse_int_prefix(r[6]) for r in rows)
    thk = sum(parse_paren_int(r[6]) for r in rows)
    return {
        "tasks": len(rows),
        "calls": calls,
        "api_sec": dur_s,
        "input": inp,
        "cached": cac,
        "uncached": max(0, inp - cac),
        "output": out,
        "thoughts": thk,
        "tps": (out / dur_s) if dur_s > 0 else 0.0,
    }


def parse_usd(cell: str) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)", cell)
    return float(m.group(1)) if m else 0.0


def recompute_pricing_block(text: str, totals: dict) -> str:
    rows = parse_markdown_rows(extract_block(text, PRICING_START, PRICING_END))
    updated: list[list[str]] = []
    for r in rows:
        if len(r) < 6:
            continue
        ri, rc, ro = parse_usd(r[1]), parse_usd(r[2]), parse_usd(r[3])
        wmul = parse_usd(r[4]) or 1.0
        plain = (totals["uncached"] * ri + totals["cached"] * rc + totals["output"] * ro) / 1e6
        if wmul > 1.0:
            hi = (totals["uncached"] * ri * wmul + totals["cached"] * rc + totals["output"] * ro) / 1e6
            equiv = f"{plain:.2f} (w/{wmul:g}x: {hi:.2f})"
        else:
            equiv = f"{plain:.2f}"
        updated.append([r[0], r[1], r[2], r[3], r[4], equiv])
    headers = ["Model", "Input USD/1M", "Cached USD/1M", "Output USD/1M", "Write Mult", "Same-Token Equiv. (USD)"]
    align = ["---", "---:", "---:", "---:", "---:", "---:"]
    return render_table(headers, updated, align)


def update_stats_file(task_rows: list[list[str]]) -> None:
    text = STATS_FILE.read_text(encoding="utf-8")
    t_headers = ["Task", "Model", "Calls", "API Time", "Input", "Cached", "Output (Thoughts)", "Eff. tok/s", "Window (UTC)"]
    t_align = ["---", "---", "---:", "---:", "---:", "---:", "---:", "---:", "---"]
    shown_rows = task_rows if task_rows else [["(none yet)", "—", "0", "0s", "0", "0 (0.0%)", "0 (0)", "—", "—"]]
    text = replace_block(text, TASKS_START, TASKS_END, render_table(t_headers, shown_rows, t_align))

    totals = sum_task_rows(task_rows)
    cache_pct = (totals["cached"] / totals["input"] * 100.0) if totals["input"] else 0.0
    tot_headers = ["Tasks", "Calls", "API Time", "Input (Uncached)", "Cached", "Output (Thoughts)", "Avg Eff. tok/s"]
    tot_align = ["---:", "---:", "---:", "---:", "---:", "---:", "---:"]
    tot_row = [[
        str(totals["tasks"]),
        str(totals["calls"]),
        fmt_duration(totals["api_sec"]),
        f"{totals['input']:,} ({totals['uncached']:,})",
        f"{totals['cached']:,} ({cache_pct:.1f}%)",
        f"{totals['output']:,} ({totals['thoughts']:,})",
        f"{totals['tps']:.1f}" if totals["calls"] else "—",
    ]]
    text = replace_block(text, TOTALS_START, TOTALS_END, render_table(tot_headers, tot_row, tot_align))
    text = replace_block(text, PRICING_START, PRICING_END, recompute_pricing_block(text, totals))
    STATS_FILE.write_text(text, encoding="utf-8")


def cmd_start(task_id: str) -> None:
    TIMER_FILE.parent.mkdir(parents=True, exist_ok=True)
    now = fmt_utc(datetime.now(timezone.utc))
    TIMER_FILE.write_text(json.dumps({"task_id": task_id, "started_at": now}, indent=2) + "\n", encoding="utf-8")
    print(f"Started stats timer for task {task_id} at {now}")


def resolve_record_start(task_id: str, existing: list[dict], events: list[dict]) -> datetime:
    if TIMER_FILE.exists():
        data = json.loads(TIMER_FILE.read_text(encoding="utf-8"))
        if data.get("task_id") == task_id and data.get("started_at"):
            return parse_iso(data["started_at"])
    if existing:
        last_win = existing[-1]["cells"][8]
        ends = re.findall(r"`([^`]+)`", last_win)
        if len(ends) >= 2:
            return parse_iso(ends[-1])
    if events:
        return datetime.fromtimestamp(parse_iso(events[0]["timestamp"]).timestamp() - 1, tz=timezone.utc)
    return datetime.now(timezone.utc)


def cmd_record(task_id: str) -> None:
    text = STATS_FILE.read_text(encoding="utf-8")
    existing = parse_existing_tasks(text)
    events = load_usage_events()
    start = resolve_record_start(task_id, existing, events)
    end = datetime.now(timezone.utc)
    agg = aggregate_events(events, start, end)
    new_row = format_task_row(task_id, agg)

    rows = [e["cells"] for e in existing if e["task"] != task_id]
    rows.append(new_row)
    update_stats_file(rows)
    if TIMER_FILE.exists():
        TIMER_FILE.unlink()
    print(f"Recorded task {task_id}: calls={agg['calls']} out={agg['output']} tps={agg['tps']:.1f}")


def git_task_end_times() -> list[tuple[str, datetime]]:
    out = subprocess.check_output(
        ["git", "log", "--reverse", "--format=%aI|%s"], cwd=ROOT, text=True, encoding="utf-8"
    )
    by_task: dict[str, datetime] = {}
    order: list[str] = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        ts, subj = line.split("|", 1)
        m = TASK_COMMIT_RE.search(subj)
        if not m:
            continue
        tid = m.group(1)
        if tid not in by_task:
            order.append(tid)
        by_task[tid] = parse_iso(ts)
    return [(tid, by_task[tid]) for tid in order]


def cmd_backfill() -> None:
    events = load_usage_events()
    if not events:
        print("No matching usage events found for this workspace.")
        return
    task_ends = git_task_end_times()
    cursor = datetime.fromtimestamp(parse_iso(events[0]["timestamp"]).timestamp() - 1, tz=timezone.utc)
    rows: list[list[str]] = []
    for tid, end in task_ends:
        agg = aggregate_events(events, cursor, end)
        rows.append(format_task_row(tid, agg))
        cursor = end
    update_stats_file(rows)
    print(f"Backfilled {len(rows)} tasks into STATS.md.")


def cmd_recompute() -> None:
    text = STATS_FILE.read_text(encoding="utf-8")
    rows = [e["cells"] for e in parse_existing_tasks(text)]
    update_stats_file(rows)
    print(f"Recomputed STATS.md totals and cloud equivalents across {len(rows)} tasks.")


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: task-stats.py <start TASK_ID | record TASK_ID | backfill | recompute>")
        return 1
    cmd = sys.argv[1]
    if cmd == "start" and len(sys.argv) >= 3:
        cmd_start(sys.argv[2])
    elif cmd == "record" and len(sys.argv) >= 3:
        cmd_record(sys.argv[2])
    elif cmd == "backfill":
        cmd_backfill()
    elif cmd == "recompute":
        cmd_recompute()
    else:
        print("Invalid arguments.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
