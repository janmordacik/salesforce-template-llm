#!/usr/bin/env python3
"""Safely register (or remove) Project Dispatcher in JetBrains Air's ~/.jetbrains/acp.json.

By default registers Project Dispatcher in multi-repository mode (without pinning
`--repo-root`), so `scripts/acp-dispatcher.py` dynamically uses the workspace `cwd`
provided by JetBrains Air on every `session/new`.

Usage:
  python scripts/install-air-dispatcher.py
  python scripts/install-air-dispatcher.py --dry-run
  python scripts/install-air-dispatcher.py --pin-repo-root
  python scripts/install-air-dispatcher.py --uninstall
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path
from typing import Any

DEFAULT_SERVER_NAME = "Project Dispatcher"
DEFAULT_ACP_CONFIG = Path.home() / ".jetbrains" / "acp.json"
DEFAULT_SCRIPT_PATH = Path(__file__).resolve().parent / "acp-dispatcher.py"
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[1]


def build_server_entry(
    *,
    python_exe: str,
    dispatcher_script: Path,
    pin_repo_root: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    args = [str(dispatcher_script.resolve())]
    if pin_repo_root is not None:
        args.extend(["--repo-root", str(pin_repo_root.resolve())])
    env: dict[str, str] = {
        "PYTHONUTF8": "1",
        "OPENAI_API_KEY": "llama-local",
    }
    if extra_env:
        env.update(extra_env)
    return {
        "command": python_exe,
        "args": args,
        "env": env,
    }


def _load_acp_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"default_mcp_settings": {}, "agent_servers": {}}
    raw = path.read_text(encoding="utf-8-sig")
    if not raw.strip():
        return {"default_mcp_settings": {}, "agent_servers": {}}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    if "agent_servers" not in data or not isinstance(data["agent_servers"], dict):
        data["agent_servers"] = {}
    return data


def _backup_file(path: Path) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d%H%M%S")
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    counter = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.bak-{stamp}-{counter}")
        counter += 1
    shutil.copy2(path, backup)
    return backup


def install_dispatcher(
    *,
    acp_config: Path = DEFAULT_ACP_CONFIG,
    server_name: str = DEFAULT_SERVER_NAME,
    python_exe: str = sys.executable,
    dispatcher_script: Path = DEFAULT_SCRIPT_PATH,
    pin_repo_root: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    resolved_script = dispatcher_script.resolve()
    if not resolved_script.is_file():
        raise FileNotFoundError(f"Dispatcher script not found: {resolved_script}")

    config = _load_acp_config(acp_config)
    entry = build_server_entry(
        python_exe=python_exe,
        dispatcher_script=resolved_script,
        pin_repo_root=pin_repo_root,
    )
    servers = config["agent_servers"]
    existing = servers.get(server_name)
    changed = existing != entry

    backup_path: Path | None = None
    if changed and not dry_run:
        acp_config.parent.mkdir(parents=True, exist_ok=True)
        if acp_config.exists():
            backup_path = _backup_file(acp_config)
        servers[server_name] = entry
        acp_config.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "action": "install",
        "acp_config": str(acp_config),
        "server_name": server_name,
        "changed": changed,
        "dry_run": dry_run,
        "backup": str(backup_path) if backup_path else "",
        "entry": entry,
    }


def uninstall_dispatcher(
    *,
    acp_config: Path = DEFAULT_ACP_CONFIG,
    server_name: str = DEFAULT_SERVER_NAME,
    dry_run: bool = False,
) -> dict[str, Any]:
    if not acp_config.exists():
        return {
            "action": "uninstall",
            "acp_config": str(acp_config),
            "server_name": server_name,
            "changed": False,
            "dry_run": dry_run,
            "backup": "",
        }
    config = _load_acp_config(acp_config)
    servers = config["agent_servers"]
    changed = server_name in servers
    backup_path: Path | None = None
    if changed and not dry_run:
        backup_path = _backup_file(acp_config)
        del servers[server_name]
        acp_config.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "action": "uninstall",
        "acp_config": str(acp_config),
        "server_name": server_name,
        "changed": changed,
        "dry_run": dry_run,
        "backup": str(backup_path) if backup_path else "",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Register or remove Project Dispatcher in JetBrains Air (~/.jetbrains/acp.json)."
    )
    parser.add_argument(
        "--acp-config",
        default=str(DEFAULT_ACP_CONFIG),
        help="Path to JetBrains Air acp.json (default: ~/.jetbrains/acp.json).",
    )
    parser.add_argument(
        "--name",
        default=DEFAULT_SERVER_NAME,
        help="Agent server display name in JetBrains Air (default: 'Project Dispatcher').",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Python interpreter path to invoke acp-dispatcher.py (default: current Python).",
    )
    parser.add_argument(
        "--dispatcher-script",
        default=str(DEFAULT_SCRIPT_PATH),
        help="Path to scripts/acp-dispatcher.py.",
    )
    parser.add_argument(
        "--pin-repo-root",
        action="store_true",
        help="Pin --repo-root to this repository instead of using JetBrains Air's active session cwd.",
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove the Project Dispatcher entry from acp.json.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be written without modifying acp.json.",
    )
    args = parser.parse_args(argv)

    acp_path = Path(args.acp_config).expanduser()
    if args.uninstall:
        res = uninstall_dispatcher(acp_config=acp_path, server_name=args.name, dry_run=args.dry_run)
        if not res["changed"]:
            print(f"[OK] '{args.name}' is not present in {acp_path} (no change).")
        elif args.dry_run:
            print(f"[DRY-RUN] Would remove '{args.name}' from {acp_path}.")
        else:
            print(f"[OK] Removed '{args.name}' from {acp_path} (backup: {res['backup']}).")
        return 0

    pin_root = DEFAULT_REPO_ROOT if args.pin_repo_root else None
    res = install_dispatcher(
        acp_config=acp_path,
        server_name=args.name,
        python_exe=args.python,
        dispatcher_script=Path(args.dispatcher_script),
        pin_repo_root=pin_root,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        status = "would update" if res["changed"] else "already up to date"
        print(f"[DRY-RUN] {acp_path} ({status}):")
        print(json.dumps({args.name: res["entry"]}, indent=2, ensure_ascii=False))
        return 0

    if not res["changed"]:
        print(f"[OK] '{args.name}' is already up to date in {acp_path}.")
    else:
        bak_note = f" (backup: {res['backup']})" if res["backup"] else ""
        mode_note = f"pinned to {pin_root}" if pin_root else "multi-repo (uses active Air workspace cwd)"
        print(f"[OK] Registered '{args.name}' in {acp_path} [{mode_note}]{bak_note}.")
        print("Restart JetBrains Air (or start a new chat) to select 'Project Dispatcher'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
