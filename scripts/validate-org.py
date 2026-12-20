#!/usr/bin/env python3
"""Salesforce org validation & deployment runner (`devorg-sandbox` by default).

Modes:
  --changed   (default, used in `npm run verify`)
              - 0 changed files under `src/` or `stubs/`: instant PASS (0s).
              - If `stubs/` changed OR the org baseline marker `.supervisor/org-deployed-sha.txt`
                is absent (org not yet seeded with `master`): runs a full combined `stubs/ + src/`
                dry-run with `--test-level RunLocalTests` in a temporary staging directory.
              - Otherwise: runs a fast scoped `--dry-run` of only the changed `src/` components
                against the live org, with `--test-level RunSpecifiedTests` for changed/paired
                `*Test.cls` classes (or `NoTestRun` for pure LWC/label edits).
  --full      Full combined `stubs/ + src/` `--dry-run` with `--test-level RunLocalTests`
              (reviewer / milestone pre-flight).
  --deploy    Full combined `stubs/ + src/` deploy with `--test-level RunLocalTests`
              (atomic rollback on any test failure) and records deployed `HEAD` SHA to
              `.supervisor/org-deployed-sha.txt` for subsequent scoped `--changed` dry-runs.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402

DEFAULT_ORG_ALIAS = os.environ.get("SF_VALIDATE_ORG", "devorg-sandbox")
DEFAULT_COOLDOWN_SEC = int(os.environ.get("SF_VALIDATE_COOLDOWN_SEC", "60"))
BASELINE_MARKER_REL = Path(".supervisor") / "org-deployed-sha.txt"
VALIDATE_STATE_REL = Path(".supervisor") / "org-validate-state.json"
IS_TEST_RE = re.compile(r"@IsTest\b", re.IGNORECASE)
IGNORED_LWC_SEGMENTS = {"__tests__", "__mocks__"}
IGNORED_BASENAMES = {"jsconfig.json", "tsconfig.json", ".DS_Store", ".eslintrc.json"}


@dataclass(frozen=True)
class OrgValidationPlan:
    mode: str  # "skip" | "scoped-dry-run" | "full-dry-run" | "deploy"
    source_dirs: tuple[str, ...]
    tests: tuple[str, ...]
    test_level: str
    reason: str


def resolve_sf_bin() -> str:
    if os.name == "nt":
        found = shutil.which("sf.cmd") or shutil.which("sf.exe") or shutil.which("sf")
        return found or "sf.cmd"
    return shutil.which("sf") or "sf"


def read_source_api_version(root: Path) -> str:
    sfdx_cfg = root / "sfdx-project.json"
    if sfdx_cfg.exists():
        try:
            data = json.loads(sfdx_cfg.read_text(encoding="utf-8"))
            ver = str(data.get("sourceApiVersion") or "").strip()
            if ver:
                return ver
        except (OSError, ValueError):
            pass
    return "65.0"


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


def current_head_sha(root: Path) -> str:
    lines = _git_lines(root, ["rev-parse", "HEAD"])
    return lines[0] if lines else ""


def is_ignored_metadata_path(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    if any(p in IGNORED_LWC_SEGMENTS for p in parts):
        return True
    name = parts[-1] if parts else ""
    if name in IGNORED_BASENAMES or name.endswith(".test.js"):
        return True
    return False


def collect_changed_paths(root: Path, base_ref: str = "master") -> list[str]:
    """Collect changed/untracked metadata paths under `src/` and `stubs/`."""
    branch = current_branch(root)
    candidates: set[str] = set()
    if branch and branch != base_ref:
        candidates.update(_git_lines(root, ["diff", "--name-only", f"{base_ref}...HEAD"]))
    candidates.update(_git_lines(root, ["diff", "--name-only", "--cached"]))
    candidates.update(_git_lines(root, ["diff", "--name-only"]))
    candidates.update(_git_lines(root, ["ls-files", "--others", "--exclude-standard"]))

    relevant: list[str] = []
    for rel in sorted(candidates):
        if not (rel.startswith("src/") or rel.startswith("stubs/")):
            continue
        if is_ignored_metadata_path(rel):
            continue
        relevant.append(rel)
    return relevant


def _apex_stem(filename: str) -> str | None:
    if filename.endswith(".cls-meta.xml"):
        return filename[: -len(".cls-meta.xml")]
    if filename.endswith(".cls"):
        return filename[: -len(".cls")]
    return None


def _is_apex_test_file(cls_path: Path) -> bool:
    if not cls_path.exists():
        return False
    try:
        return bool(IS_TEST_RE.search(cls_path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return False


def plan_org_validation(
    root: Path,
    *,
    requested_mode: str,
    changed_paths: list[str],
    baseline_exists: bool,
) -> OrgValidationPlan:
    """Decide whether to skip, run scoped dry-run, full dry-run, or full deploy."""
    if requested_mode == "deploy":
        return OrgValidationPlan(
            mode="deploy",
            source_dirs=("src",),
            tests=(),
            test_level="RunLocalTests",
            reason="Full combined stubs + src deploy with RunLocalTests",
        )

    if requested_mode == "full":
        return OrgValidationPlan(
            mode="full-dry-run",
            source_dirs=("src",),
            tests=(),
            test_level="RunLocalTests",
            reason="Full combined stubs + src dry-run with RunLocalTests",
        )

    # requested_mode == "changed"
    changed_paths = [p for p in changed_paths if Path(p).name not in {".gitkeep", ".DS_Store"}]
    if not changed_paths:
        return OrgValidationPlan(
            mode="skip",
            source_dirs=(),
            tests=(),
            test_level="NoTestRun",
            reason="No src/ or stubs/ changes to validate on org",
        )

    stubs_changed = any(p.startswith("stubs/") for p in changed_paths)
    deleted_any = any(not (root / p).exists() for p in changed_paths)

    if stubs_changed or not baseline_exists or deleted_any:
        why = (
            "stubs/ modified"
            if stubs_changed
            else ("org baseline not yet deployed (.supervisor/org-deployed-sha.txt absent)" if not baseline_exists else "metadata deletion detected")
        )
        return OrgValidationPlan(
            mode="full-dry-run",
            source_dirs=("src",),
            tests=(),
            test_level="RunLocalTests",
            reason=f"Full combined stubs + src dry-run ({why})",
        )

    source_dirs: list[str] = []
    seen_dirs: set[str] = set()
    tests: list[str] = []
    seen_tests: set[str] = set()

    def _add_dir(rel: str) -> None:
        if rel not in seen_dirs:
            seen_dirs.add(rel)
            source_dirs.append(rel)

    def _add_test(name: str) -> None:
        if name not in seen_tests:
            seen_tests.add(name)
            tests.append(name)

    classes_dir = root / "src" / "main" / "default" / "classes"

    for rel in changed_paths:
        parts = Path(rel).parts
        # Apex class under src/main/default/classes/
        if len(parts) >= 5 and parts[:4] == ("src", "main", "default", "classes"):
            stem = _apex_stem(parts[4])
            if stem:
                cls_rel = f"src/main/default/classes/{stem}.cls"
                cls_path = classes_dir / f"{stem}.cls"
                if cls_path.exists():
                    _add_dir(cls_rel)
                    if _is_apex_test_file(cls_path):
                        _add_test(stem)
                    else:
                        paired_test = classes_dir / f"{stem}Test.cls"
                        if _is_apex_test_file(paired_test):
                            _add_test(f"{stem}Test")
                continue

        # LWC bundle under src/main/default/lwc/<bundle>/...
        if len(parts) >= 5 and parts[:4] == ("src", "main", "default", "lwc"):
            bundle_rel = f"src/main/default/lwc/{parts[4]}"
            if (root / bundle_rel).is_dir():
                _add_dir(bundle_rel)
                continue

        # Labels or any other SFDX metadata file under src/
        if (root / rel).exists():
            _add_dir(rel)

    if not source_dirs:
        return OrgValidationPlan(
            mode="skip",
            source_dirs=(),
            tests=(),
            test_level="NoTestRun",
            reason="No deployable src/ metadata units in changed paths",
        )

    test_level = "RunSpecifiedTests" if tests else "NoTestRun"
    return OrgValidationPlan(
        mode="scoped-dry-run",
        source_dirs=tuple(source_dirs),
        tests=tuple(tests),
        test_level=test_level,
        reason=f"Scoped dry-run of {len(source_dirs)} changed component(s) ({test_level})",
    )


def _apex_meta_xml(api_version: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ApexClass xmlns="http://soap.sforce.com/2006/04/metadata">\n'
        f"    <apiVersion>{api_version}</apiVersion>\n"
        "    <status>Active</status>\n"
        "</ApexClass>\n"
    )


def _ignore_copy(_dir: str, names: list[str]) -> set[str]:
    return {
        n
        for n in names
        if n in IGNORED_LWC_SEGMENTS or n in IGNORED_BASENAMES or n.endswith(".test.js")
    }


def build_combined_staging(root: Path, staging_dir: Path) -> Path:
    """Assemble `src/` + `stubs/*.cls` (with generated `-meta.xml`) for full org dry-run/deploy."""
    api_version = read_source_api_version(root)
    for cfg in ("sfdx-project.json", ".forceignore"):
        src_cfg = root / cfg
        if src_cfg.exists():
            shutil.copy2(src_cfg, staging_dir / cfg)

    shutil.copytree(root / "src", staging_dir / "src", ignore=_ignore_copy)

    stubs_dir = root / "stubs"
    dest_classes = staging_dir / "src" / "main" / "default" / "classes"
    dest_classes.mkdir(parents=True, exist_ok=True)
    if stubs_dir.exists():
        for cls_file in sorted(stubs_dir.glob("*.cls")):
            shutil.copy2(cls_file, dest_classes / cls_file.name)
            meta_src = stubs_dir / f"{cls_file.name}-meta.xml"
            meta_dest = dest_classes / f"{cls_file.name}-meta.xml"
            if meta_src.exists():
                shutil.copy2(meta_src, meta_dest)
            else:
                meta_dest.write_text(_apex_meta_xml(api_version), encoding="utf-8")

    return staging_dir


def build_sf_command(plan: OrgValidationPlan, org_alias: str) -> list[str]:
    cmd = [
        resolve_sf_bin(),
        "project",
        "deploy",
        "start",
        "--target-org",
        org_alias,
        "--test-level",
        plan.test_level,
        "--concise",
    ]
    if plan.mode != "deploy":
        cmd.append("--dry-run")
    for sdir in plan.source_dirs:
        cmd.extend(["--source-dir", sdir])
    for test_name in plan.tests:
        cmd.extend(["--tests", test_name])
    return cmd


DEFAULT_MAX_OUTPUT_LINES = 80


def compact_sf_deploy_output(raw_text: str, *, max_lines: int = DEFAULT_MAX_OUTPUT_LINES) -> str:
    """Keep concise sf output verbatim; truncate huge cascading failure tables cleanly."""
    lines = raw_text.splitlines()
    if max_lines <= 0 or len(lines) <= max_lines:
        return raw_text
    head_n = max(10, int(max_lines * 0.65))
    tail_n = max(5, max_lines - head_n)
    omitted = len(lines) - head_n - tail_n
    if omitted <= 0:
        return raw_text
    return "\n".join(
        [
            *lines[:head_n],
            f"[validate-org] ... truncated {omitted} middle output line(s) (re-run with --verbose for full table) ...",
            *lines[-tail_n:],
        ]
    ) + "\n"


def _run_sf_deploy(cmd: list[str], *, cwd: Path, verbose: bool = False) -> tuple[int, str]:
    if verbose:
        proc = subprocess.run(cmd, cwd=str(cwd), check=False)
        return proc.returncode, ""
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    compacted = compact_sf_deploy_output(combined) if combined.strip() else ""
    if compacted:
        sys.stdout.write(compacted)
    return proc.returncode, compacted


def compute_plan_fingerprint(plan: OrgValidationPlan, org_alias: str, root: Path) -> str:
    """Deterministic SHA-256 over target org, plan mode/tests, and file contents."""
    h = hashlib.sha256()
    h.update(f"{org_alias}|{plan.mode}|{plan.test_level}|{','.join(plan.tests)}\n".encode("utf-8"))

    roots_to_hash: list[Path] = []
    if plan.mode in ("full-dry-run", "deploy"):
        for rel in ("src", "stubs"):
            p = root / rel
            if p.exists():
                roots_to_hash.append(p)
    else:
        for rel in plan.source_dirs:
            p = root / rel
            if p.exists():
                roots_to_hash.append(p)
                meta = Path(f"{p}-meta.xml")
                if meta.exists():
                    roots_to_hash.append(meta)

    files: list[Path] = []
    for entry in roots_to_hash:
        if entry.is_file():
            files.append(entry)
        elif entry.is_dir():
            for fp in sorted(entry.rglob("*")):
                if not fp.is_file():
                    continue
                if any(seg in IGNORED_LWC_SEGMENTS for seg in fp.parts):
                    continue
                if fp.name in IGNORED_BASENAMES or fp.name.endswith(".test.js"):
                    continue
                files.append(fp)

    for fp in sorted({f.resolve() for f in files}):
        try:
            rel_posix = fp.relative_to(root.resolve()).as_posix()
        except ValueError:
            rel_posix = fp.name
        h.update(rel_posix.encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(fp.read_bytes())
        except OSError:
            pass
        h.update(b"\n")
    return h.hexdigest()


def _load_validate_state(root: Path) -> dict[str, object]:
    p = root / VALIDATE_STATE_REL
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_validate_state(root: Path, state: dict[str, object]) -> None:
    p = root / VALIDATE_STATE_REL
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def execute_plan(
    plan: OrgValidationPlan,
    *,
    org_alias: str,
    root: Path = ROOT,
    verbose: bool = False,
    cooldown_sec: int = DEFAULT_COOLDOWN_SEC,
    use_cache: bool = True,
    runner: Callable[[list[str], Path, bool], tuple[int, str]] | None = None,
    now_fn: Callable[[], float] = time.time,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    if plan.mode == "skip":
        print(f"OK: {plan.reason} (org '{org_alias}').")
        return 0

    run_fn = runner or (lambda cmd, cwd, verb: _run_sf_deploy(cmd, cwd=cwd, verbose=verb))
    fp = compute_plan_fingerprint(plan, org_alias, root)
    state = _load_validate_state(root)

    # 1) Hash-cache guard: never burn org API calls on identical unchanged code
    if plan.mode != "deploy" and use_cache and state.get("fingerprint") == fp and state.get("org") == org_alias:
        cached_rc = int(state.get("exit_code", 1))
        cached_out = str(state.get("output") or "")
        if cached_rc == 0:
            print(f"[validate-org] CACHE HIT (0 API calls, unchanged files): previous dry-run PASSED on '{org_alias}'.")
            return 0
        print(
            "[validate-org] NO_CODE_CHANGE (0 API calls): files are identical to previous FAILED dry-run. "
            "Fix the reported src/ error before re-running validate:org!"
        )
        if cached_out.strip():
            sys.stdout.write(cached_out if cached_out.endswith("\n") else cached_out + "\n")
        return cached_rc

    # 2) Rate-limit cooldown guard: max 1 org dry-run per cooldown_sec (default 60s)
    if plan.mode != "deploy" and cooldown_sec > 0 and state.get("org") == org_alias:
        last_ts = state.get("last_run_epoch")
        if isinstance(last_ts, (int, float)):
            elapsed = now_fn() - float(last_ts)
            if 0 <= elapsed < cooldown_sec:
                wait_s = cooldown_sec - elapsed
                print(
                    f"[validate-org] Rate-limit guard: waiting {wait_s:.1f}s "
                    f"(min {cooldown_sec}s between calls to '{org_alias}')..."
                )
                sleep_fn(wait_s)

    print(f"[validate-org] {plan.reason} -> target org '{org_alias}'")
    if plan.mode == "scoped-dry-run":
        print(f"[validate-org] components: {', '.join(plan.source_dirs)}")
        if plan.tests:
            print(f"[validate-org] tests: {', '.join(plan.tests)}")
        cmd = build_sf_command(plan, org_alias)
        rc, out = run_fn(cmd, root, verbose)
        _save_validate_state(
            root,
            {
                "org": org_alias,
                "mode": plan.mode,
                "fingerprint": fp,
                "exit_code": rc,
                "last_run_epoch": now_fn(),
                "output": out,
            },
        )
        return rc

    # full-dry-run or deploy: stage combined stubs/ + src/
    with tempfile.TemporaryDirectory(prefix="sf-org-validate-", ignore_cleanup_errors=True) as tmp:
        staging_dir = build_combined_staging(root, Path(tmp))
        cmd = build_sf_command(plan, org_alias)
        rc, out = run_fn(cmd, staging_dir, verbose)
        _save_validate_state(
            root,
            {
                "org": org_alias,
                "mode": plan.mode,
                "fingerprint": fp,
                "exit_code": rc,
                "last_run_epoch": now_fn(),
                "output": out,
            },
        )
        if rc == 0 and plan.mode == "deploy":
            marker = root / BASELINE_MARKER_REL
            marker.parent.mkdir(parents=True, exist_ok=True)
            sha = current_head_sha(root) or "deployed"
            marker.write_text(f"{sha}\n", encoding="utf-8")
            print(f"[validate-org] Recorded org baseline marker: {BASELINE_MARKER_REL.as_posix()} ({sha[:12]})")
        return rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate or deploy Salesforce metadata against a dev org.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--changed", action="store_true", help="Validate only changed src/ components (default)")
    mode_group.add_argument("--full", action="store_true", help="Full dry-run of stubs + src with RunLocalTests")
    mode_group.add_argument("--deploy", action="store_true", help="Deploy stubs + src with RunLocalTests and record baseline")
    parser.add_argument("--org", default=DEFAULT_ORG_ALIAS, help=f"Target Salesforce CLI org alias (default: {DEFAULT_ORG_ALIAS})")
    parser.add_argument("--base", default="", help="Base git ref for changed-file detection (default: active integration branch / master)")
    parser.add_argument("--verbose", action="store_true", help="Disable output line cap and stream raw sf output")
    parser.add_argument(
        "--cooldown",
        type=int,
        default=DEFAULT_COOLDOWN_SEC,
        help=f"Minimum seconds between live dry-run calls to the org (default: {DEFAULT_COOLDOWN_SEC}; 0 disables)",
    )
    parser.add_argument("--no-cache", action="store_true", help="Force live org dry-run even if file hash matches last run")
    args = parser.parse_args(argv)

    base_ref = hc.resolve_default_base_branch(ROOT, args.base)
    requested_mode = "deploy" if args.deploy else ("full" if args.full else "changed")
    changed = collect_changed_paths(ROOT, base_ref=base_ref) if requested_mode == "changed" else []
    baseline_exists = (ROOT / BASELINE_MARKER_REL).exists()
    plan = plan_org_validation(
        ROOT,
        requested_mode=requested_mode,
        changed_paths=changed,
        baseline_exists=baseline_exists,
    )
    return execute_plan(
        plan,
        org_alias=args.org,
        root=ROOT,
        verbose=args.verbose,
        cooldown_sec=max(0, args.cooldown),
        use_cache=not args.no_cache,
    )


if __name__ == "__main__":
    raise SystemExit(main())
