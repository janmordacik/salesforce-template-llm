#!/usr/bin/env python3
"""Check Qwen Code managed-memory dream freshness when AutoDream is disabled.

Mirrors Qwen Code's built-in AutoDream thresholds (DEFAULT_AUTO_DREAM_MIN_HOURS=24,
DEFAULT_AUTO_DREAM_MIN_SESSIONS=5). Read-only advisory check (always exits 0)
for interactive sessions so the agent reminds the user to run `/dream` during
idle time when automatic background AutoDream is disabled to protect 1-GPU runs.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent


def workspace_slug(path: Path) -> str:
    return re.sub(r"[^a-z0-9]", "-", str(path.resolve()).lower())


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def is_auto_dream_enabled() -> bool:
    user_cfg = read_json(Path.home() / ".qwen" / "settings.json")
    proj_cfg = read_json(ROOT / ".qwen" / "settings.json")
    user_val = user_cfg.get("memory", {}).get("enableManagedAutoDream")
    proj_val = proj_cfg.get("memory", {}).get("enableManagedAutoDream")
    if proj_val is not None:
        return bool(proj_val)
    if user_val is not None:
        return bool(user_val)
    return True


def parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def count_sessions_since(chats_dir: Path, since_dt: datetime | None, exclude_sid: str) -> int:
    if not chats_dir.exists():
        return 0
    since_ts = since_dt.timestamp() if since_dt else 0.0
    count = 0
    for chat_file in chats_dir.glob("*.jsonl"):
        if exclude_sid and chat_file.stem == exclude_sid:
            continue
        try:
            if chat_file.stat().st_mtime > since_ts:
                count += 1
        except OSError:
            continue
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="Check Qwen Code /dream freshness (Qwen defaults: 24h & 5 sessions).")
    parser.add_argument("--max-hours", type=float, default=24.0, help="Hours since last /dream (Qwen default: 24).")
    parser.add_argument("--min-sessions", type=int, default=5, help="Sessions since last /dream (Qwen default: 5).")
    parser.add_argument("--min-files", type=int, default=3, help="Minimum memory files before reminding (default: 3).")
    parser.add_argument("--quiet-if-ok", action="store_true", help="Print nothing when dream is fresh or auto-managed.")
    args = parser.parse_args()

    if is_auto_dream_enabled():
        if not args.quiet_if_ok:
            print("[DREAM-OK] Automatic AutoDream is enabled; manual reminder not needed.")
        return 0

    proj_dir = Path.home() / ".qwen" / "projects" / workspace_slug(ROOT)
    mem_dir = proj_dir / "memory"
    mem_files = [p for p in mem_dir.rglob("*.md") if p.is_file()] if mem_dir.exists() else []
    if len(mem_files) < args.min_files:
        if not args.quiet_if_ok:
            print(f"[DREAM-OK] Only {len(mem_files)} memory file(s) (< {args.min_files}); /dream not due.")
        return 0

    meta = read_json(proj_dir / "meta.json")
    last_dt = parse_iso(str(meta.get("lastDreamAt", "")))
    last_sid = str(meta.get("lastDreamSessionId", ""))
    sessions_since = count_sessions_since(proj_dir / "chats", last_dt, last_sid)
    now = datetime.now(timezone.utc)

    if last_dt is None:
        if sessions_since >= args.min_sessions:
            print(
                f"[DREAM-DUE] AutoDream is disabled, /dream has never run "
                f"({sessions_since} sessions, {len(mem_files)} memory files). "
                "Remind the user to run `/dream` during idle time (prefer a fast 100% VRAM model)."
            )
            return 0
        if not args.quiet_if_ok:
            print(f"[DREAM-OK] /dream has never run, only {sessions_since}/{args.min_sessions} sessions so far.")
        return 0

    age_hours = (now - last_dt).total_seconds() / 3600.0
    if age_hours >= args.max_hours and sessions_since >= args.min_sessions:
        days = age_hours / 24.0
        print(
            f"[DREAM-DUE] Last /dream ran {age_hours:.1f}h ({days:.1f}d) ago across {sessions_since} newer session(s) "
            f"(thresholds: {args.max_hours:.0f}h & {args.min_sessions} sessions, {len(mem_files)} memory files). "
            "Remind the user to run `/dream` during idle time (prefer a fast 100% VRAM model)."
        )
        return 0

    if not args.quiet_if_ok:
        print(
            f"[DREAM-OK] Last /dream ran {age_hours:.1f}h ago, {sessions_since}/{args.min_sessions} newer session(s) "
            f"(thresholds: {args.max_hours:.0f}h & {args.min_sessions} sessions, {len(mem_files)} memory files)."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
