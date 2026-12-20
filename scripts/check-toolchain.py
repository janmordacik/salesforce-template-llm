#!/usr/bin/env python3
"""Cross-platform preflight checker for all required workbench CLI tools (Python 3 stdlib only).

Exits 0 if all required tools are reachable; exits 1 if any required tool is missing.
Optional tools (e.g. llama-server binary path) emit [WARN] unless --strict-llm is passed.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


def first_line(text: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("»") and "Warning:" not in s:
            return s
    return text.strip().splitlines()[0] if text.strip() else ""


def probe(cmd: list[str]) -> tuple[bool, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        out = (res.stdout or "") + "\n" + (res.stderr or "")
        return res.returncode == 0, first_line(out)
    except Exception as exc:
        return False, str(exc)


def find_renmy() -> str | None:
    on_path = shutil.which("renmy")
    if on_path:
        return on_path
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            cand = Path(local) / "Programs" / "Renmy" / "renmy.exe"
            if cand.exists():
                return str(cand)
    return None


def find_llama_server(custom_dir: Path | None) -> str | None:
    on_path = shutil.which("llama-server")
    if on_path:
        return on_path
    candidates: list[Path] = []
    if custom_dir:
        candidates.extend([custom_dir / "llama-server.exe", custom_dir / "bin" / "llama-server.exe", custom_dir / "llama-server", custom_dir / "bin" / "llama-server"])
    env_dir = os.environ.get("LLAMA_CPP_DIR")
    if env_dir:
        p = Path(env_dir)
        candidates.extend([p / "llama-server.exe", p / "bin" / "llama-server.exe", p / "llama-server", p / "bin" / "llama-server"])
    if os.name == "nt":
        candidates.extend([Path(r"D:\ai\llama-cpp\bin\llama-server.exe"), Path(r"D:\ai\llama-cpp\llama-server.exe")])
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify workbench toolchain prerequisites.")
    parser.add_argument("--llama-dir", type=Path, default=None, help="Directory containing llama-server (or bin/llama-server).")
    parser.add_argument("--strict-llm", action="store_true", help="Fail non-zero if llama-server is not found locally.")
    args = parser.parse_args()

    missing_required = 0

    def check_bin(label: str, exe: str | None, version_args: list[str], required: bool = True) -> None:
        nonlocal missing_required
        if not exe:
            tag = "[FAIL]" if required else "[WARN]"
            print(f"{tag:6s} {label:22s} NOT FOUND")
            if required:
                missing_required += 1
            return
        ok, ver = probe([exe, *version_args])
        if ok:
            print(f"[OK]   {label:22s} {ver} ({exe})")
        else:
            tag = "[FAIL]" if required else "[WARN]"
            print(f"{tag:6s} {label:22s} error: {ver} ({exe})")
            if required:
                missing_required += 1

    check_bin("git", shutil.which("git"), ["--version"])
    check_bin("node", shutil.which("node"), ["--version"])
    check_bin("npm", shutil.which("npm"), ["--version"])
    check_bin("python", shutil.which("python") or shutil.which("python3"), ["--version"])
    check_bin("java (OpenJDK 21+)", shutil.which("java"), ["-version"])
    check_bin("sf (Salesforce CLI)", shutil.which("sf"), ["--version"])
    check_bin("renmy (nimbus)", find_renmy(), ["--version"])
    check_bin("gitleaks", shutil.which("gitleaks"), ["version"])
    check_bin("qwen (Qwen Code)", shutil.which("qwen"), ["--version"])
    check_bin("llama-server", find_llama_server(args.llama_dir), ["--version"], required=args.strict_llm)

    # Verify Salesforce Code Analyzer plugin
    sf_bin = shutil.which("sf")
    if sf_bin:
        res = subprocess.run([sf_bin, "plugins"], capture_output=True, text=True, timeout=20)
        combined = (res.stdout or "") + "\n" + (res.stderr or "")
        ca_line = next((ln.strip() for ln in combined.splitlines() if "code-analyzer" in ln.lower()), "")
        if ca_line:
            print(f"[OK]   {'sf code-analyzer':22s} {ca_line}")
        else:
            print(f"[FAIL] {'sf code-analyzer':22s} plugin not installed (run: sf plugins install code-analyzer)")
            missing_required += 1

    java_home = os.environ.get("JAVA_HOME", "")
    print(f"[INFO] {'JAVA_HOME':22s} {java_home or '(unset — set JAVA_HOME if sf code-analyzer fails to locate JDK)'}")

    if missing_required:
        print(f"\nPreflight FAILED: {missing_required} required tool(s) missing.")
        return 1
    print("\nPreflight OK: all required workbench tools are installed and reachable.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
