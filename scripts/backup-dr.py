#!/usr/bin/env python3
"""Cross-platform Disaster Recovery (DR) backup script (Python 3 stdlib only).

Creates a verified, GDrive-safe DR archive:
  - bundles/qwen-repo.bundle      (full `git bundle --all`, verified via `git bundle verify`)
  - bundles/dr-configs.bundle     (git-versioned history of external configs, verified)
  - current/configs/              (unpacked current settings/hooks/presets — never OAuth/tokens)
  - current/docs/                 (unpacked key DR docs: INSTALL.md, WORKBENCH.md, IDE-START.md, FRONTIER-INIT.md)
  - current/MANIFEST.json         (metadata + SHA-256 checksums)

Runs `gitleaks` against the unpacked archive before optionally mirroring to a Google Drive
directory (`--gdrive-dir` or `WORKBENCH_GDRIVE_DR_DIR`). Never copies raw `.git/` into Google Drive.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BACKUP_ROOT = ROOT / ".supervisor" / "backups"
CONFIGS_REPO_DIR = ROOT / ".supervisor" / "dr-configs-repo"

FORBIDDEN_NAME_PREFIXES = ("oauth", "credentials", "auth", ".env")
KEY_DR_DOCS = (
    "docs/setup/INSTALL.md",
    "worker/WORKBENCH.md",
    "docs/setup/IDE-START.md",
    "docs/setup/FRONTIER-INIT.md",
)


def run(cmd: list[str], cwd: Path = ROOT, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, cwd=str(cwd), text=True, capture_output=True)
    if check and result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    return result


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_forbidden_filename(name: str) -> bool:
    lower = name.lower()
    return any(lower.startswith(prefix) for prefix in FORBIDDEN_NAME_PREFIXES)


def copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def collect_config_sources(llama_preset: Path | None) -> list[tuple[str, Path]]:
    home = Path.home()
    candidates: list[tuple[str, Path]] = [
        ("QWEN.md", ROOT / "QWEN.md"),
        ("project-qwen-settings.json", ROOT / ".qwen" / "settings.json"),
        ("user-qwen-settings.json", home / ".qwen" / "settings.json"),
        ("inbox-hook.mjs", home / ".qwen" / "hooks" / "inbox-hook.mjs"),
        ("jetbrains-acp.json", home / ".jetbrains" / "acp.json"),
    ]
    if llama_preset is not None:
        candidates.append(("models-preset.ini", llama_preset))
    else:
        env_preset = os.environ.get("LLAMA_PRESET_INI")
        if env_preset:
            candidates.append(("models-preset.ini", Path(env_preset)))
        elif os.name == "nt":
            default_win_preset = Path(r"D:\ai\llama-cpp\models-preset.ini")
            if default_win_preset.exists():
                candidates.append(("models-preset.ini", default_win_preset))
    if os.name == "nt":
        for strata_name in ("strata-unsloth-ud-iq4_xs.json", "strata-uncensored-i1-iq4_xs.json"):
            strata_cfg = Path(r"D:\ai\polystrata\terminal") / strata_name
            if strata_cfg.exists():
                candidates.append((strata_name, strata_cfg))

    collected: list[tuple[str, Path]] = []
    for target_name, src in candidates:
        if is_forbidden_filename(src.name) or is_forbidden_filename(target_name):
            raise RuntimeError(f"Refusing to archive forbidden secret file: {src}")
        if src.exists() and src.is_file():
            collected.append((target_name, src))
        else:
            print(f"[SKIP] Optional config not found: {src}")
    return collected


def sync_configs_git_repo(configs_dir: Path, timestamp: str, bundle_dst: Path) -> bool:
    """Version external configs in `.supervisor/dr-configs-repo/` and export a verified bundle."""
    CONFIGS_REPO_DIR.mkdir(parents=True, exist_ok=True)
    if not (CONFIGS_REPO_DIR / ".git").exists():
        run(["git", "init", "-b", "main"], cwd=CONFIGS_REPO_DIR)
        run(["git", "config", "user.name", "workbench-dr-backup"], cwd=CONFIGS_REPO_DIR)
        run(["git", "config", "user.email", "dr-backup@local"], cwd=CONFIGS_REPO_DIR)

    repo_configs = CONFIGS_REPO_DIR / "configs"
    if repo_configs.exists():
        shutil.rmtree(repo_configs)
    shutil.copytree(configs_dir, repo_configs)

    run(["git", "add", "-A"], cwd=CONFIGS_REPO_DIR)
    status = run(["git", "status", "--porcelain"], cwd=CONFIGS_REPO_DIR).stdout.strip()
    has_commits = run(["git", "rev-parse", "--verify", "HEAD"], cwd=CONFIGS_REPO_DIR, check=False).returncode == 0
    if status or not has_commits:
        msg = f"backup(dr-configs): snapshot {timestamp}"
        run(["git", "commit", "--allow-empty", "-m", msg], cwd=CONFIGS_REPO_DIR)

    bundle_dst.parent.mkdir(parents=True, exist_ok=True)
    run(["git", "bundle", "create", str(bundle_dst), "--all"], cwd=CONFIGS_REPO_DIR)
    run(["git", "bundle", "verify", str(bundle_dst)], cwd=CONFIGS_REPO_DIR)
    return bool(status)


def run_gitleaks_scan(target_dir: Path) -> None:
    import tempfile

    gitleaks = shutil.which("gitleaks")
    if not gitleaks:
        print("[WARN] gitleaks not found in PATH — skipping secret scan (install gitleaks for full DR safety).")
        return
    cfg = ROOT / ".gitleaks.toml"
    rep = Path(tempfile.gettempdir()) / f"dr-gitleaks-{os.getpid()}.json"
    rep.unlink(missing_ok=True)
    cmd = [
        gitleaks,
        "detect",
        "--no-git",
        "--source",
        str(target_dir.resolve()),
        "--redact",
        "--report-format",
        "json",
        "--report-path",
        str(rep),
    ]
    if cfg.exists():
        cmd.extend(["--config", str(cfg.resolve())])
    try:
        res = run(cmd, cwd=ROOT, check=False)
        findings = json.loads(rep.read_text(encoding="utf-8")) if rep.exists() and rep.stat().st_size > 0 else []
    finally:
        rep.unlink(missing_ok=True)

    # Private DR backups legitimately store machine-local user paths in host configs,
    # but MUST hard-fail on any real secret, API key, private key, or Salesforce token.
    real_secrets = [f for f in findings if f.get("RuleID") != "hardcoded-local-user-path"]
    local_paths = len(findings) - len(real_secrets)
    if real_secrets or (res.returncode not in (0, 1)):
        summary = "\n".join(
            f"  - {f.get('RuleID')} in {f.get('File')}:{f.get('StartLine')}" for f in real_secrets
        )
        raise RuntimeError(
            f"GITLEAKS FAILED on {target_dir} ({len(real_secrets)} secret finding(s))! "
            f"Refusing to publish/mirror backup.\n{summary or res.stderr}"
        )
    display = target_dir.relative_to(ROOT).as_posix() if target_dir.resolve().is_relative_to(ROOT) else str(target_dir)
    print(
        f"[OK] gitleaks secret scan clean on {display} "
        f"(0 secrets; {local_paths} expected machine-local path(s) in private DR configs)"
    )


def _clear_readonly_and_retry(func, path: str, exc: BaseException) -> None:
    if isinstance(exc, PermissionError):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    else:
        raise exc


def rmtree_force(path: Path) -> None:
    for attempt in range(3):
        try:
            shutil.rmtree(path, onexc=_clear_readonly_and_retry)
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.5)


def sync_dir_in_place(src_dir: Path, dst_dir: Path) -> None:
    """Mirror src_dir into dst_dir without deleting existing DriveFS directories."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    expected_files: set[Path] = set()
    for src_file in src_dir.rglob("*"):
        if src_file.is_file():
            rel = src_file.relative_to(src_dir)
            dst_file = dst_dir / rel
            copy_atomic(src_file, dst_file)
            expected_files.add(rel)

    for dst_file in list(dst_dir.rglob("*")):
        if dst_file.is_file() and dst_file.relative_to(dst_dir) not in expected_files:
            try:
                os.chmod(dst_file, stat.S_IWRITE)
                dst_file.unlink()
            except OSError:
                pass


def mirror_to_gdrive(local_backup: Path, gdrive_dir: Path, timestamp: str, keep_snapshots: int) -> None:
    gdrive_dir.mkdir(parents=True, exist_ok=True)

    # 1. Sync `current/` in-place (avoids DriveFS ReadOnly directory rmdir locks)
    dst_current = gdrive_dir / "current"
    sync_dir_in_place(local_backup / "current", dst_current)

    # 2. Atomically replace latest bundles (`bundles/*.bundle`)
    dst_bundles = gdrive_dir / "bundles"
    dst_bundles.mkdir(parents=True, exist_ok=True)
    for bundle in (local_backup / "bundles").glob("*.bundle"):
        copy_atomic(bundle, dst_bundles / bundle.name)

    # 3. Optional dated bundle snapshots with rotation
    if keep_snapshots > 0:
        snaps_root = gdrive_dir / "snapshots"
        snap_dir = snaps_root / timestamp
        snap_dir.mkdir(parents=True, exist_ok=True)
        for bundle in (local_backup / "bundles").glob("*.bundle"):
            copy_atomic(bundle, snap_dir / bundle.name)
        copy_atomic(local_backup / "current" / "MANIFEST.json", snap_dir / "MANIFEST.json")

        existing = sorted([p for p in snaps_root.iterdir() if p.is_dir()])
        while len(existing) > keep_snapshots:
            oldest = existing.pop(0)
            rmtree_force(oldest)
            print(f"[ROTATE] Removed old GDrive snapshot: {oldest.name}")

    print(f"[OK] Mirrored DR archive to Google Drive: {gdrive_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create verified local & optional Google Drive DR backup.")
    parser.add_argument(
        "--gdrive-dir",
        type=Path,
        default=Path(os.environ["WORKBENCH_GDRIVE_DR_DIR"]) if os.environ.get("WORKBENCH_GDRIVE_DR_DIR") else None,
        help="Optional Google Drive DR directory (or set WORKBENCH_GDRIVE_DR_DIR env var).",
    )
    parser.add_argument(
        "--llama-preset",
        type=Path,
        default=None,
        help="Optional path to llama.cpp models-preset.ini (or set LLAMA_PRESET_INI).",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_BACKUP_ROOT,
        help="Local backup root directory (default: .supervisor/backups).",
    )
    parser.add_argument(
        "--keep-snapshots",
        type=int,
        default=3,
        help="Number of dated bundle snapshots to keep in GDrive snapshots/ (default: 3; 0 disables).",
    )
    parser.add_argument(
        "--skip-secret-scan",
        action="store_true",
        help="Skip gitleaks scan on unpacked backup files (not recommended).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be backed up without writing files.",
    )
    args = parser.parse_args()

    timestamp = datetime.now().strftime("%Y%m%d-%H%M")
    out_dir = args.output_root / timestamp
    current_dir = out_dir / "current"
    configs_dir = current_dir / "configs"
    docs_dir = current_dir / "docs"
    bundles_dir = out_dir / "bundles"

    configs = collect_config_sources(args.llama_preset)
    docs = [ROOT / name for name in KEY_DR_DOCS if (ROOT / name).exists()]

    if args.dry_run:
        print(f"[DRY-RUN] Local backup target: {out_dir}")
        print(f"[DRY-RUN] Configs ({len(configs)}): {[name for name, _ in configs]}")
        print(f"[DRY-RUN] Key DR docs ({len(docs)}): {[p.name for p in docs]}")
        print(f"[DRY-RUN] Bundles: qwen-repo.bundle, dr-configs.bundle")
        print(f"[DRY-RUN] Google Drive mirror: {args.gdrive_dir or '(disabled — pass --gdrive-dir or set WORKBENCH_GDRIVE_DR_DIR)'}")
        return 0

    configs_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    bundles_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy unpacked configs & key DR docs
    for target_name, src in configs:
        shutil.copy2(src, configs_dir / target_name)
    for doc in docs:
        shutil.copy2(doc, docs_dir / doc.name)

    # 2. Scan unpacked current/ for leaked secrets BEFORE creating bundles or mirroring
    if not args.skip_secret_scan:
        run_gitleaks_scan(current_dir)

    # 3. Create & verify main repository Git bundle
    repo_bundle = bundles_dir / "qwen-repo.bundle"
    run(["git", "bundle", "create", str(repo_bundle), "--all"], cwd=ROOT)
    run(["git", "bundle", "verify", str(repo_bundle)], cwd=ROOT)
    print(f"[OK] Verified main repo bundle: {repo_bundle.name} ({repo_bundle.stat().st_size:,} bytes)")

    # 4. Version external configs in private local git repo & create verified bundle
    configs_bundle = bundles_dir / "dr-configs.bundle"
    changed = sync_configs_git_repo(configs_dir, timestamp, configs_bundle)
    print(
        f"[OK] Verified configs bundle: {configs_bundle.name} ({configs_bundle.stat().st_size:,} bytes, "
        f"config_changed={changed})"
    )

    # 5. Write MANIFEST.json with SHA-256 checksums
    head_sha = run(["git", "rev-parse", "HEAD"], cwd=ROOT).stdout.strip()
    refs_out = run(["git", "show-ref"], cwd=ROOT).stdout.strip().splitlines()
    checksums: dict[str, str] = {}
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.json":
            rel = p.relative_to(out_dir).as_posix()
            checksums[rel] = sha256_file(p)

    manifest = {
        "created_at": datetime.now().astimezone().isoformat(),
        "timestamp": timestamp,
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "repo_head": head_sha,
        "repo_refs": refs_out,
        "excluded_policy": ["oauth*", "credentials*", "auth*", ".env*", "node_modules/", ".nimbus/"],
        "sha256": checksums,
    }
    (current_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print(f"[OK] Local DR backup ready: {out_dir}")

    # 6. Optional mirror to Google Drive
    if args.gdrive_dir:
        mirror_to_gdrive(out_dir, args.gdrive_dir, timestamp, args.keep_snapshots)
    else:
        print("[INFO] Google Drive mirror skipped (pass --gdrive-dir <path> or set WORKBENCH_GDRIVE_DR_DIR).")

    return 0


if __name__ == "__main__":
    sys.exit(main())
