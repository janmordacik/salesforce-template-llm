#!/usr/bin/env python3
"""Shared loader for declarative project verification & guardrail configuration (`harness.json`).

Keeps the core harness (task-cli, verify, post-edit-check, hooks, ledger, pre-commit,
Project Dispatcher) 100% domain- and stack-agnostic. Any project — software or hardware
engineering — defines its deliverable directories, protected verifier tools, verify steps,
post-edit checks, and test file patterns in `<repo-root>/harness.json`.

When `harness.json` is absent (for example in legacy or minimal test repositories),
sensible backward-compatible defaults are applied.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

DEFAULT_ROOT = Path(__file__).resolve().parents[1]

CORE_PROTECTED_FILES = frozenset({
    "harness.json",
    "ops/status.md",
    "ops/kanban.md",
    "ops/journal.md",
    "ops/stats.md",
    "ops/agent_metrics.yaml",
    "tasks/root.md",
    "qwen.md",
    ".gitleaks.toml",
    ".gitignore",
})

CORE_PROTECTED_PREFIXES = (
    "ops/",
    "worker/",
    "scripts/",
    "tools/",
    ".githooks/",
    ".qwen/",
    ".supervisor/",
    ".tool-out/",
    "inputs/",
    "knowledge/",
    "tasks/todo/",
    "tasks/active/",
    "tasks/done/",
    "docs/milestone-review-",
)

DEFAULT_DELIVERABLE_DIRS = ("src/", "stubs/")
DEFAULT_DOC_DIRS = ("docs/",)
DEFAULT_TOOLCHAIN_WATCH_FILES = (
    "harness.json",
    "package.json",
    "package-lock.json",
    "eslint.config.js",
    "jest.config.js",
    ".forceignore",
    "sfdx-project.json",
    ".lsp.json",
    "tsconfig.json",
    "tsconfig.lwc-check.json",
    "lwc-paths.tsconfig.json",
)
DEFAULT_TOOLCHAIN_WATCH_PREFIXES = ("scripts/", "tools/", "knowledge/")
DEFAULT_TEST_FILE_PATTERNS = (
    r"(?:^|/)test/test_.*\.py$",
    r"(?:^|/)__tests__/.*\.(?:test|spec)\.[jt]sx?$",
    r"\.(?:test|spec)\.[jt]sx?$",
    r"Test\.cls$",
    r"Test\.java$",
    r"_test\.go$",
)

DEFAULT_VERIFY_COMMAND_PATTERNS = (
    r"\bpython3?\s+scripts[/\\]verify\.py\b",
    r"\bpython3?\s+tools[/\\][\w.-]+\.py\b",
    r"\bnpm(?:\.cmd)?\s+(?:test\b|run\s+(?:verify|validate(?::[\w-]+)?|test(?::[\w-]+)?|lint|typecheck:lwc|analyze:apex(?::full)?)\b)",
    r"\bpython3?\s+scripts[/\\](?:run-renmy\.py|validate-org\.py|analyze-apex\.py|validate-sfdx-and-contracts\.py|validate-workbench\.py|check-coverage\.py)\b",
    r"\bnode\s+scripts[/\\]verify-local-ci\.js\b",
    r"\brenmy\s+(?:test|validate)\b",
    r"\b(?:sfdx-lwc-jest|eslint|tsc|pytest|unittest|mvn\s+test|gradle\s+test|cargo\s+test|go\s+test|dotnet\s+test)\b",
)

DEFAULT_READONLY_SUBTASK_PATTERNS = (
    r"python3?\s+scripts[/\\]verify\.py\b",
    r"python3?\s+tools[/\\][\w.-]+\.py\b",
    r"python3?\s+scripts[/\\](?:validate-sfdx-and-contracts\.py|analyze-apex\.py|validate-org\.py|run-renmy\.py|check-coverage\.py)\b",
    r"npm(?:\.cmd)?\s+run\s+(?:typecheck:lwc|analyze:apex(?::full)?)\b",
)

DEFAULT_LEDGER_EXPECTATIONS: tuple[dict[str, Any], ...] = (
    {
        "label": "verify",
        "claimPattern": r"\b(?:npm\s+run\s+verify|python3?\s+scripts[/\\]verify\.py)\b",
        "targetSubstrings": ["npm run verify", "verify-local-ci", "scripts/verify.py", "scripts\\verify.py"],
    },
    {
        "label": "renmy test",
        "claimPattern": r"\brenmy\s+test\b",
        "targetAllOf": ["renmy", "test"],
        "orTargetSubstrings": ["npm run verify", "scripts/verify.py"],
    },
    {
        "label": "renmy validate",
        "claimPattern": r"\brenmy\s+validate\b",
        "allowIdeCheck": True,
        "targetAllOf": ["renmy", "validate"],
        "orTargetSubstrings": ["npm run verify", "scripts/verify.py"],
    },
    {
        "label": "npm test / jest",
        "claimPattern": r"\b(?:npm\s+test|sfdx-lwc-jest)\b",
        "targetSubstrings": ["npm test", "npm run test", "jest", "npm run validate", "npm run verify", "scripts/verify.py"],
    },
    {
        "label": "npm run lint / eslint",
        "claimPattern": r"\b(?:npm\s+run\s+lint|eslint)\b",
        "allowIdeCheck": True,
        "targetSubstrings": ["lint", "eslint", "npm run validate", "npm run verify", "scripts/verify.py"],
    },
    {
        "label": "analyze:apex",
        "claimPattern": r"\b(?:npm\s+run\s+analyze:apex|analyze:apex)\b",
        "targetSubstrings": ["analyze:apex", "code-analyzer", "npm run verify", "scripts/verify.py"],
    },
    {
        "label": "validate:docs",
        "claimPattern": r"\b(?:npm\s+run\s+validate:docs|validate:docs)\b",
        "targetSubstrings": ["validate:docs", "validate-workbench", "npm run validate", "npm run verify", "scripts/verify.py"],
    },
)

DEFAULT_POST_EDIT_CHECKS: tuple[dict[str, Any], ...] = (
    {
        "name": "renmy validate",
        "okLabel": "renmy validate OK",
        "extensions": [".cls", ".trigger"],
        "pathPrefixes": ["src/"],
        "cmd": ["{python}", "scripts/run-renmy.py", "validate", "{file}"],
    },
    {
        "name": "validate:contracts",
        "okLabel": "contracts OK",
        "extensions": [".cls", ".trigger", ".js"],
        "pathPrefixes": ["src/"],
        "cmd": ["{python}", "scripts/validate-sfdx-and-contracts.py", "--contracts"],
        "filterToFile": True,
    },
    {
        "name": "eslint",
        "okLabel": "eslint OK",
        "extensions": [".js"],
        "pathPrefixes": ["src/"],
        "cmd": ["{eslint}", "{file}"],
    },
    {
        "name": "validate:sfdx",
        "okLabel": "sfdx layout OK",
        "extensions": [".html"],
        "suffixes": [".js-meta.xml", ".cls-meta.xml", ".labels-meta.xml"],
        "pathPrefixes": ["src/"],
        "cmd": ["{python}", "scripts/validate-sfdx-and-contracts.py", "--sfdx"],
        "filterToFile": True,
        "unrelatedOkLabel": "sfdx layout OK (unrelated sibling pending)",
    },
)


def _norm_dir(p: str) -> str:
    s = p.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    if s and not s.endswith("/"):
        s += "/"
    return s


def _norm_file(p: str) -> str:
    s = p.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _compile_union(patterns: tuple[str, ...]) -> re.Pattern[str]:
    clean = [p for p in patterns if p and p.strip()]
    if not clean:
        return re.compile(r"(?!x)x")
    return re.compile("(?:" + "|".join(clean) + ")", re.IGNORECASE)


@dataclass(frozen=True)
class HarnessConfig:
    root: Path
    config_path: Path | None
    project_name: str
    domain: str
    deliverable_dirs: tuple[str, ...]
    doc_dirs: tuple[str, ...]
    protected_dirs: tuple[str, ...]
    protected_toolchain_files: frozenset[str]
    toolchain_watch_prefixes: tuple[str, ...]
    test_file_patterns: tuple[str, ...]
    verify_command: tuple[str, ...]
    verify_steps: tuple[dict[str, Any], ...]
    post_edit_checks: tuple[dict[str, Any], ...]
    verify_command_patterns: tuple[str, ...]
    readonly_subtask_patterns: tuple[str, ...]
    ledger_expectations: tuple[dict[str, Any], ...]

    @property
    def has_manifest(self) -> bool:
        return self.config_path is not None

    @property
    def master_protected_prefixes(self) -> tuple[str, ...]:
        seen: list[str] = []
        for pref in (*self.deliverable_dirs, *self.doc_dirs):
            if pref and pref not in seen:
                seen.append(pref)
        return tuple(seen)

    @property
    def forbidden_edit_files(self) -> frozenset[str]:
        return frozenset({*CORE_PROTECTED_FILES, *(f.lower() for f in self.protected_toolchain_files)})

    @property
    def forbidden_edit_prefixes(self) -> tuple[str, ...]:
        seen: list[str] = []
        for pref in (*CORE_PROTECTED_PREFIXES, *(d.lower() for d in self.protected_dirs)):
            if pref and pref not in seen:
                seen.append(pref)
        return tuple(seen)

    @property
    def test_file_re(self) -> re.Pattern[str]:
        return _compile_union(self.test_file_patterns)

    @property
    def verify_tracked_cmd_re(self) -> re.Pattern[str]:
        return _compile_union(self.verify_command_patterns)

    def is_deliverable_path(self, rel_path: str) -> bool:
        norm = _norm_file(rel_path)
        return any(norm.startswith(pref) for pref in self.deliverable_dirs)

    def is_doc_path(self, rel_path: str) -> bool:
        norm = _norm_file(rel_path)
        return any(norm.startswith(pref) for pref in self.doc_dirs)

    def is_test_file(self, rel_path: str) -> bool:
        norm = _norm_file(rel_path)
        return bool(self.test_file_re.search(norm))

    def is_toolchain_watch_path(self, rel_path: str) -> bool:
        norm = _norm_file(rel_path)
        if norm in self.protected_toolchain_files or norm.lower() in {f.lower() for f in self.protected_toolchain_files}:
            return True
        return any(norm.startswith(pref) for pref in self.toolchain_watch_prefixes)

    def needs_full_verify(self, rel_path: str) -> bool:
        return self.is_deliverable_path(rel_path) or self.is_toolchain_watch_path(rel_path)

    def resolve_verify_command(self) -> list[str]:
        if self.verify_command:
            return [sys.executable if tok == "{python}" else tok for tok in self.verify_command]
        verify_py = self.root / "scripts" / "verify.py"
        if self.has_manifest and self.verify_steps and verify_py.is_file():
            return [sys.executable, str(verify_py)]
        pkg_json = self.root / "package.json"
        if pkg_json.is_file():
            try:
                pkg = json.loads(pkg_json.read_text(encoding="utf-8-sig"))
                scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
                if isinstance(scripts, dict) and "verify" in scripts:
                    npm_bin = "npm.cmd" if sys.platform == "win32" else "npm"
                    return [npm_bin, "run", "verify"]
            except Exception:
                pass
        if verify_py.is_file():
            return [sys.executable, str(verify_py)]
        npm_bin = "npm.cmd" if sys.platform == "win32" else "npm"
        return [npm_bin, "run", "verify"]

    def build_ledger_expectations(self) -> list[tuple[str, re.Pattern[str], Any]]:
        out: list[tuple[str, re.Pattern[str], Any]] = []
        for spec in self.ledger_expectations:
            label = str(spec.get("label") or "").strip()
            claim_pat = str(spec.get("claimPattern") or "").strip()
            if not label or not claim_pat:
                continue
            allow_ide = bool(spec.get("allowIdeCheck", False))
            substrings = tuple(str(s).lower() for s in (spec.get("targetSubstrings") or []) if str(s).strip())
            all_of = tuple(str(s).lower() for s in (spec.get("targetAllOf") or []) if str(s).strip())
            or_substrings = tuple(str(s).lower() for s in (spec.get("orTargetSubstrings") or []) if str(s).strip())

            def _make_pred(
                _allow_ide: bool = allow_ide,
                _subs: tuple[str, ...] = substrings,
                _all_of: tuple[str, ...] = all_of,
                _or_subs: tuple[str, ...] = or_substrings,
            ):
                def _pred(entry: dict[str, Any]) -> bool:
                    cat = entry.get("category")
                    if _allow_ide and cat == "ide_check":
                        return True
                    if cat != "shell":
                        return False
                    target = str(entry.get("target") or "").lower()
                    if _subs and any(k in target for k in _subs):
                        return True
                    if _all_of and all(k in target for k in _all_of):
                        return True
                    if _or_subs and any(k in target for k in _or_subs):
                        return True
                    return False

                return _pred

            out.append((label, re.compile(claim_pat, re.IGNORECASE), _make_pred()))
        return out


def load_harness_config(root: Path | None = None) -> HarnessConfig:
    repo_root = (root or DEFAULT_ROOT).resolve()
    cfg_path = repo_root / "harness.json"
    raw: dict[str, Any] = {}
    has_file = False
    if cfg_path.is_file():
        loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            raw = loaded
            has_file = True

    project = raw.get("project") if isinstance(raw.get("project"), dict) else {}
    paths = raw.get("paths") if isinstance(raw.get("paths"), dict) else {}
    verify = raw.get("verify") if isinstance(raw.get("verify"), dict) else {}
    matchers = raw.get("verificationMatchers") if isinstance(raw.get("verificationMatchers"), dict) else {}

    def _dir_tuple(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        if key not in paths:
            return default
        vals = paths.get(key)
        if not isinstance(vals, list):
            return default
        cleaned = tuple(_norm_dir(str(v)) for v in vals if str(v).strip())
        return cleaned

    def _str_tuple(container: dict[str, Any], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        if key not in container:
            return default
        vals = container.get(key)
        if not isinstance(vals, list):
            return default
        return tuple(str(v).strip() for v in vals if str(v).strip())

    deliverable_dirs = _dir_tuple("deliverableDirs", DEFAULT_DELIVERABLE_DIRS)
    doc_dirs = _dir_tuple("docDirs", DEFAULT_DOC_DIRS)
    protected_dirs = _dir_tuple("protectedDirs", ("ops/", "worker/", "scripts/", "tools/", "knowledge/", "inputs/"))

    raw_toolchain_files = _str_tuple(paths, "protectedToolchainFiles", DEFAULT_TOOLCHAIN_WATCH_FILES)
    protected_toolchain_files = frozenset({"harness.json", *(_norm_file(f) for f in raw_toolchain_files)})

    toolchain_watch_prefixes = _dir_tuple("toolchainWatchPrefixes", DEFAULT_TOOLCHAIN_WATCH_PREFIXES)
    test_file_patterns = _str_tuple(paths, "testFilePatterns", DEFAULT_TEST_FILE_PATTERNS)

    raw_verify_cmd = verify.get("command")
    verify_command = (
        tuple(str(tok) for tok in raw_verify_cmd if str(tok).strip())
        if isinstance(raw_verify_cmd, list)
        else ()
    )
    raw_steps = verify.get("steps")
    verify_steps = (
        tuple(step for step in raw_steps if isinstance(step, dict))
        if isinstance(raw_steps, list)
        else ()
    )

    if "postEditChecks" in raw and isinstance(raw.get("postEditChecks"), list):
        post_edit_checks = tuple(item for item in raw["postEditChecks"] if isinstance(item, dict))
    else:
        post_edit_checks = DEFAULT_POST_EDIT_CHECKS if not has_file else ()

    verify_cmd_patterns = _str_tuple(matchers, "verifyCommands", DEFAULT_VERIFY_COMMAND_PATTERNS)
    readonly_subtask_patterns = _str_tuple(matchers, "readOnlySubtaskCommands", DEFAULT_READONLY_SUBTASK_PATTERNS)

    if "ledgerExpectations" in matchers and isinstance(matchers.get("ledgerExpectations"), list):
        ledger_expectations = tuple(item for item in matchers["ledgerExpectations"] if isinstance(item, dict))
    else:
        ledger_expectations = DEFAULT_LEDGER_EXPECTATIONS

    return HarnessConfig(
        root=repo_root,
        config_path=cfg_path if has_file else None,
        project_name=str(project.get("name") or repo_root.name),
        domain=str(project.get("domain") or ("generic" if has_file else "salesforce")),
        deliverable_dirs=deliverable_dirs,
        doc_dirs=doc_dirs,
        protected_dirs=protected_dirs,
        protected_toolchain_files=protected_toolchain_files,
        toolchain_watch_prefixes=toolchain_watch_prefixes,
        test_file_patterns=test_file_patterns,
        verify_command=verify_command,
        verify_steps=verify_steps,
        post_edit_checks=post_edit_checks,
        verify_command_patterns=verify_cmd_patterns,
        readonly_subtask_patterns=readonly_subtask_patterns,
        ledger_expectations=ledger_expectations,
    )


def is_integration_branch(branch: str) -> bool:
    """Return True for supported integration branches (`master`, `main`, or `develop/<slug>`)."""
    b = (branch or "").strip()
    return b in ("master", "main") or (b.startswith("develop/") and len(b) > len("develop/"))


def _git_stdout(root: Path, args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def get_branch_base_branch(root: Path, branch: str) -> str:
    """Read recorded integration base branch from `git config branch.<branch>.baseBranch`."""
    b = (branch or "").strip()
    if not b:
        return ""
    return _git_stdout(root, ["config", "--get", f"branch.{b}.baseBranch"])


def set_branch_base_branch(root: Path, branch: str, base_branch: str) -> None:
    """Persist integration base branch in `git config branch.<branch>.baseBranch`."""
    b = (branch or "").strip()
    base = (base_branch or "").strip()
    if not b or not base:
        return
    try:
        subprocess.run(
            ["git", "config", f"branch.{b}.baseBranch", base],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        pass


def resolve_default_base_branch(root: Path, explicit: str | None = None, *, fallback: str = "master") -> str:
    """Resolve the active integration base branch for CLI/verify commands.

    Priority:
    1. Explicit CLI flag (`explicit`), if non-empty.
    2. Current checked-out branch if it is an integration branch (`master`, `main`, `develop/*`).
    3. Recorded `branch.<current>.baseBranch` if that ref exists in the repo.
    4. Fallback (`master`).
    """
    if explicit and explicit.strip():
        return explicit.strip()
    cur = _git_stdout(root, ["symbolic-ref", "--short", "HEAD"])
    if is_integration_branch(cur):
        return cur
    if cur:
        recorded = get_branch_base_branch(root, cur)
        if recorded and _git_stdout(root, ["rev-parse", "--verify", "--quiet", recorded]):
            return recorded
    return fallback


_SLOW_MODEL_HINTS = (
    "glm-5",
    "glm5",
    "architect",
    "320b",
    "400b",
    "671b",
    "685b",
    "deepseek-r1",
    "opus",
)


@dataclass(frozen=True)
class ModelRuntimeProfile:
    """Model-aware wall-time, soft-limit watchdog, and stream-lifetime settings."""

    tier: str  # "fast" | "slow-architect"
    max_wall_time: str
    soft_wall_time_sec: int
    stall_warning_sec: int
    stream_max_lifetime_ms: int
    reviewer_max_turns: int


def resolve_model_runtime_profile(model: str, *, role: str = "developer") -> ModelRuntimeProfile:
    """Return timeout and soft-limit watchdog defaults scaled to model speed tier.

    Large MoE / Architect models (e.g. `glm-5.3-architect` at ~7-13 tok/s) require
    longer stream lifetimes and wall-time ceilings than fast daily models
    (`qwen3.8-flash-next` at ~65-72 tok/s), plus soft-limit warnings so a supervising
    agent (`admin` or user) can inspect live logs before deciding to terminate.
    """
    low = (model or "").strip().lower()
    is_slow = any(hint in low for hint in _SLOW_MODEL_HINTS)
    is_reviewer = (role or "").strip().lower() in ("reviewer", "senior-reviewer", "architect")
    if is_slow:
        return ModelRuntimeProfile(
            tier="slow-architect",
            max_wall_time="45m" if is_reviewer else "60m",
            soft_wall_time_sec=1200 if is_reviewer else 1800,
            stall_warning_sec=420,
            stream_max_lifetime_ms=5_400_000,
            reviewer_max_turns=20,
        )
    return ModelRuntimeProfile(
        tier="fast",
        max_wall_time="20m" if is_reviewer else "30m",
        soft_wall_time_sec=600 if is_reviewer else 900,
        stall_warning_sec=240,
        stream_max_lifetime_ms=2_700_000,
        reviewer_max_turns=40,
    )


VRAM_HYGIENE_TIP = (
    "GPU VRAM tip: check real adapter VRAM before heavy local runs via `scripts/cleanup-vram.ps1 -StatusOnly` "
    "— close HW-accelerated browsers (`firefox.exe`) or try `Win+Ctrl+Shift+B`; if real unexplained non-LLM "
    "VRAM still exceeds 1.5 GB, run manual `scripts/cleanup-vram.cmd` when idle (see `docs/setup/IDE-START.md`)."
)

_BROWSER_PROCS = frozenset({"firefox", "chrome", "msedge", "brave", "opera"})
_LLM_SERVER_PROCS = frozenset({"strata-poly", "strata", "llama-server"})


def _win_sys_exe(*rel_parts: str) -> str:
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    return str(Path(sys_root).joinpath(*rel_parts))


def _effective_dwm_leak_gb(entries: list[dict[str, Any]]) -> tuple[float, float | None]:
    """Return `(effective_dwm_gb, adapter_dedicated_gb_or_none)`.

    When total GPU Adapter Dedicated VRAM (`_adapter` sentinel) is present, caps the per-process
    `dwm.exe` figure by `max(0, adapter_dedicated - llm_dedicated - browser_dedicated)` so WDDM
    shared-surface double-counting in `\\GPU Process Memory` cannot trigger false leak alarms.
    """
    dwm_reported = sum(
        float(item.get("dedicated_gb") or 0.0)
        for item in entries
        if str(item.get("name") or "").strip().lower() == "dwm"
    )
    adapter_entries = [
        float(item.get("dedicated_gb") or 0.0)
        for item in entries
        if str(item.get("name") or "").strip().lower() == "_adapter"
    ]
    if not adapter_entries:
        return dwm_reported, None
    adapter_ded = max(adapter_entries)
    llm_ded = sum(
        float(item.get("dedicated_gb") or 0.0)
        for item in entries
        if str(item.get("name") or "").strip().lower() in _LLM_SERVER_PROCS
    )
    browser_ded = sum(
        float(item.get("dedicated_gb") or 0.0)
        for item in entries
        if str(item.get("name") or "").strip().lower() in _BROWSER_PROCS
    )
    unexplained = max(0.0, adapter_ded - llm_ded - browser_ded)
    return min(dwm_reported, unexplained), adapter_ded


def format_vram_leak_warning(entries: list[dict[str, Any]]) -> str:
    """Build a concise read-only warning if real desktop VRAM leaks or LLM PCIe spillover are detected."""
    alerts: list[str] = []
    effective_dwm_gb, adapter_ded = _effective_dwm_leak_gb(entries)
    dwm_alerted = False
    for item in entries:
        name = str(item.get("name") or "").strip().lower()
        if not name or name == "_adapter":
            continue
        pid = item.get("pid")
        ded = float(item.get("dedicated_gb") or 0.0)
        shr = float(item.get("shared_gb") or 0.0)
        pid_label = f" (PID {pid})" if pid else ""
        if name == "dwm" and ded >= 1.5 and effective_dwm_gb >= 1.5 and not dwm_alerted:
            dwm_alerted = True
            if adapter_ded is not None:
                alerts.append(
                    f"`dwm.exe`{pid_label} holds ~**{effective_dwm_gb:.2f} GB** real Dedicated VRAM "
                    f"(reported {ded:.2f} GB; Adapter total={adapter_ded:.2f} GB)"
                )
            else:
                alerts.append(f"`dwm.exe`{pid_label} holds **{ded:.2f} GB** Dedicated VRAM")
        elif name in _BROWSER_PROCS and ded >= 0.8:
            alerts.append(f"`{name}.exe`{pid_label} holds **{ded:.2f} GB** Dedicated VRAM")
        elif name in _LLM_SERVER_PROCS and shr >= 0.5:
            # PolyStrata intentionally offloads huge MoE weights (>10 GB) into Shared/System RAM.
            if adapter_ded is not None and name in {"strata", "strata-poly"} and shr >= 10.0:
                continue
            alerts.append(
                f"`{name}`{pid_label} spills **{shr:.2f} GB** into Shared RAM (PCIe spillover; Dedicated={ded:.2f} GB)"
            )
    if not alerts:
        return ""
    return (
        "**GPU VRAM Leak / Spillover Warning:** "
        + "; ".join(alerts)
        + ". Try `Win+Ctrl+Shift+B` and re-check (`scripts/cleanup-vram.ps1 -StatusOnly`); if real non-LLM VRAM "
        "remains >1.5 GB, run manual `scripts/cleanup-vram.cmd` when idle or disable browser HW acceleration."
    )


def probe_windows_vram_entries(timeout_sec: float = 5.0) -> list[dict[str, Any]]:
    """Best-effort Windows GPU Adapter + per-process VRAM probe (>100 MB). Returns [] on non-Windows or error."""
    if sys.platform != "win32":
        return []
    ps_cmd = (
        "$out = New-Object System.Collections.ArrayList; "
        "$adDed = 0.0; $adShr = 0.0; $adOk = $false; "
        "Get-Counter '\\GPU Adapter Memory(*)\\Dedicated Usage','\\GPU Adapter Memory(*)\\Shared Usage' "
        "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty CounterSamples | ForEach-Object { "
        "$gb = [math]::Round($_.CookedValue / 1GB, 3); "
        "if ($_.Path -like '*Dedicated Usage') { if ($gb -gt $adDed) { $adDed = $gb }; $adOk = $true } "
        "elseif ($_.Path -like '*Shared Usage') { if ($gb -gt $adShr) { $adShr = $gb } } }; "
        "if ($adOk) { [void]$out.Add(@{ pid=0; name='_adapter'; dedicated_gb=$adDed; shared_gb=$adShr }) }; "
        "$agg = @{}; "
        "Get-Counter '\\GPU Process Memory(*)\\Dedicated Usage','\\GPU Process Memory(*)\\Shared Usage' "
        "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty CounterSamples | "
        "Where-Object { $_.CookedValue -gt 100MB } | ForEach-Object { "
        "$m = [regex]::Match($_.InstanceName, 'pid_(\\d+)_'); "
        "if (-not $m.Success) { return }; "
        "$p = [int]$m.Groups[1].Value; "
        "if (-not $agg.ContainsKey($p)) { "
        "$n = (Get-Process -Id $p -ErrorAction SilentlyContinue).ProcessName; "
        "$agg[$p] = @{ pid=$p; name=($n -as [string]); dedicated_gb=0.0; shared_gb=0.0 } }; "
        "$gb = [math]::Round($_.CookedValue / 1GB, 3); "
        "if ($_.Path -like '*Dedicated Usage') { $agg[$p].dedicated_gb += $gb } "
        "elseif ($_.Path -like '*Shared Usage') { $agg[$p].shared_gb += $gb } }; "
        "foreach ($v in $agg.Values) { [void]$out.Add($v) }; "
        "@($out) | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            [_win_sys_exe("System32", "WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-Command", ps_cmd],
            cwd=str(Path.home()),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return []
        raw = json.loads(proc.stdout.strip())
        return raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    except Exception:
        return []


def probe_windows_vram_warning(timeout_sec: float = 5.0) -> str:
    """Return a formatted read-only GPU VRAM leak/spillover warning, or '' when healthy."""
    entries = probe_windows_vram_entries(timeout_sec=timeout_sec)
    return format_vram_leak_warning(entries) if entries else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect or evaluate harness.json configuration.")
    parser.add_argument("--repo-root", default="", help="Repository root path (default: parent of scripts/).")
    parser.add_argument(
        "--check-staged-needs-verify",
        action="store_true",
        help="Exit 0 if any git-staged file requires full verification, exit 1 otherwise.",
    )
    parser.add_argument(
        "--print-verify-cmd",
        action="store_true",
        help="Print JSON array of the resolved verify command.",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print parsed harness configuration summary as JSON.",
    )
    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve() if args.repo_root else DEFAULT_ROOT
    cfg = load_harness_config(root)

    if args.check_staged_needs_verify:
        proc = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMRD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        staged = [line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]
        return 0 if any(cfg.needs_full_verify(p) for p in staged) else 1

    if args.print_verify_cmd:
        print(json.dumps(cfg.resolve_verify_command(), ensure_ascii=False))
        return 0

    print(
        json.dumps(
            {
                "project": cfg.project_name,
                "domain": cfg.domain,
                "has_manifest": cfg.has_manifest,
                "deliverable_dirs": list(cfg.deliverable_dirs),
                "doc_dirs": list(cfg.doc_dirs),
                "protected_dirs": list(cfg.protected_dirs),
                "protected_toolchain_files": sorted(cfg.protected_toolchain_files),
                "verify_steps": [s.get("name") for s in cfg.verify_steps],
                "post_edit_checks": [c.get("name") for c in cfg.post_edit_checks],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
