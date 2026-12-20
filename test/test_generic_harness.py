#!/usr/bin/env python3
"""Integration tests proving the harness is 100% domain- and stack-agnostic.

Uses a non-software hardware/electrical-engineering fixture ("beech-wood transformer" /
"transformátor z bukového dřeva") with ZERO `package.json`, ZERO `src/`, and ZERO Node/npm:
- `inputs/assignment.md` defines the design requirements (flux, max B, core spec).
- `tools/check_magnetic_flux.py` is a locked domain verifier checking core material
  permeability and cross-section against the required magnetic flux.
- `harness.json` declaratively maps `design/` as deliverables, `tools/` as protected,
  and wires `verify.steps` + `postEditChecks` to `tools/check_magnetic_flux.py`.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import harness_config as hc  # noqa: E402


def _load_script_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HOOK = _load_script_module("task_guard_hook_generic_test", "task-guard-hook.py")

TASK_ID = "20261206230000"

CHECK_MAGNETIC_FLUX_PY = '''#!/usr/bin/env python3
"""Deterministic domain verifier for transformer core magnetic flux & cross-section."""

from __future__ import annotations

import json
from pathlib import Path
import sys


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("FAIL: usage: check_magnetic_flux.py <design/core.json>")
        return 1
    path = Path(argv[1])
    if not path.is_file():
        print(f"FAIL: missing core specification file: {path}")
        return 1

    data = json.loads(path.read_text(encoding="utf-8"))
    material = str(data.get("material") or "").strip().lower()
    mu_r = float(data.get("relative_permeability") or 0.0)
    flux_wb = float(data.get("design_flux_wb") or 0.0)
    b_max_t = float(data.get("max_flux_density_t") or 0.0)
    area_m2 = float(data.get("cross_section_m2") or 0.0)

    errors: list[str] = []
    if mu_r < 500.0:
        errors.append(
            f"FAIL: material '{material}' has relative_permeability={mu_r} (< 500 ferromagnetic minimum); "
            "wood/non-ferromagnetic core cannot sustain transformer magnetic flux."
        )
    if flux_wb <= 0.0 or b_max_t <= 0.0:
        errors.append("FAIL: design_flux_wb and max_flux_density_t must be > 0.")
    else:
        required_area = flux_wb / b_max_t
        if area_m2 < required_area:
            errors.append(
                f"FAIL: core cross_section_m2={area_m2:.6f} m^2 is smaller than required "
                f"S_min = Phi / B_max = {required_area:.6f} m^2 for Phi={flux_wb} Wb, B_max={b_max_t} T."
            )

    if errors:
        for err in errors:
            print(err)
        return 1

    b_actual = flux_wb / area_m2
    print(
        f"PASS: material={material} (mu_r={mu_r:.0f}), S={area_m2:.6f} m^2 >= "
        f"{flux_wb / b_max_t:.6f} m^2, B={b_actual:.3f} T <= {b_max_t:.3f} T"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
'''

HARNESS_MANIFEST = {
    "$schema_version": 1,
    "project": {
        "name": "beech-wood-transformer",
        "domain": "electrical-engineering",
    },
    "paths": {
        "deliverableDirs": ["design/"],
        "docDirs": ["docs/"],
        "protectedDirs": ["tools/", "scripts/", "inputs/", "worker/", "ops/", "knowledge/", ".supervisor/", ".qwen/"],
        "protectedToolchainFiles": ["harness.json"],
        "toolchainWatchPrefixes": ["scripts/", "tools/"],
        "testFilePatterns": [r"(?:^|/)test/test_.*\.py$"],
    },
    "verify": {
        "steps": [
            {
                "name": "magnetic-flux",
                "cmd": ["{python}", "tools/check_magnetic_flux.py", "design/core.json"],
            }
        ]
    },
    "postEditChecks": [
        {
            "name": "magnetic-flux",
            "okLabel": "magnetic-flux OK",
            "extensions": [".json"],
            "pathPrefixes": ["design/"],
            "cmd": ["{python}", "tools/check_magnetic_flux.py", "{file}"],
        }
    ],
    "verificationMatchers": {
        "verifyCommands": [
            r"\bpython3?\s+scripts[/\\]verify\.py\b",
            r"\bpython3?\s+tools[/\\]check_magnetic_flux\.py\b",
        ],
        "readOnlySubtaskCommands": [
            r"python3?\s+scripts[/\\]verify\.py\b",
            r"python3?\s+tools[/\\]check_magnetic_flux\.py\b",
        ],
        "ledgerExpectations": [
            {
                "label": "verify",
                "claimPattern": r"\bpython3?\s+scripts[/\\]verify\.py\b",
                "targetSubstrings": ["scripts/verify.py", "scripts\\verify.py"],
            },
            {
                "label": "magnetic-flux",
                "claimPattern": r"\bcheck_magnetic_flux\.py\b",
                "allowIdeCheck": True,
                "targetSubstrings": ["check_magnetic_flux.py", "scripts/verify.py"],
            },
        ],
    },
}


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr}\n{proc.stdout}")
    return proc


def _create_transformer_repo(tmp_root: Path, *, initial_core: dict) -> Path:
    repo = tmp_root / "beech-wood-transformer"
    repo.mkdir(parents=True, exist_ok=True)

    # Copy domain-agnostic harness scripts only (NO package.json, NO src/)
    scripts_dst = repo / "scripts"
    scripts_dst.mkdir(parents=True, exist_ok=True)
    for fname in (
        "harness_config.py",
        "verify.py",
        "post-edit-check.py",
        "task-cli.py",
        "task-guard-hook.py",
        "tool_ledger.py",
        "task_run_tracker.py",
        "verify-tool-ledger.py",
        "out-view.py",
        "task-stats.py",
    ):
        shutil.copy2(SCRIPTS_DIR / fname, scripts_dst / fname)

    hooks_dst = scripts_dst / "githooks"
    hooks_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SCRIPTS_DIR / "githooks" / "pre-commit", hooks_dst / "pre-commit")

    # Project manifest & domain verifier tool
    (repo / "harness.json").write_text(json.dumps(HARNESS_MANIFEST, indent=2) + "\n", encoding="utf-8")
    (repo / "tools").mkdir(parents=True, exist_ok=True)
    (repo / "tools" / "check_magnetic_flux.py").write_text(CHECK_MAGNETIC_FLUX_PY, encoding="utf-8")

    # Assignment, deliverable, docs, tasks, ops
    (repo / "inputs").mkdir(parents=True, exist_ok=True)
    (repo / "inputs" / "assignment.md").write_text(
        "# Assignment: Transformer Core\n\n"
        "Original prompt: Vyrob transformátor z bukového dřeva.\n"
        "Design magnetic flux: Phi = 0.004 Wb, max B = 1.2 T.\n"
        "Must pass `tools/check_magnetic_flux.py`.\n",
        encoding="utf-8",
    )
    (repo / "design").mkdir(parents=True, exist_ok=True)
    (repo / "design" / "core.json").write_text(json.dumps(initial_core, indent=2) + "\n", encoding="utf-8")
    (repo / "docs").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "README.md").write_text("# Beech-Wood Transformer Docs\n", encoding="utf-8")

    for q in ("todo", "active", "done"):
        (repo / "tasks" / q).mkdir(parents=True, exist_ok=True)
        (repo / "tasks" / q / ".gitkeep").write_text("", encoding="utf-8")

    (repo / "tasks" / "ROOT.md").write_text(
        "# Task Root\n\n"
        "| ID | Task | Role | State | Review | Branch |\n"
        "|---|---|---|---|---|---|\n"
        f"| {TASK_ID} | [core-design](todo/{TASK_ID}-feature-core-design.md) | developer | READY | NONE | - |\n",
        encoding="utf-8",
    )
    (repo / "tasks" / "todo" / f"{TASK_ID}-feature-core-design.md").write_text(
        "# Task: Design transformer core satisfying magnetic flux\n\n"
        f"- id: {TASK_ID}\n"
        "- type: feature\n"
        "- role: developer\n"
        "- state: READY\n"
        "- review: NONE\n"
        "- parent: ROOT\n"
        "- branch: -\n\n"
        "## Scope\n\n"
        "1. Size `design/core.json` with a ferromagnetic material and cross-section sufficient for 0.004 Wb at <= 1.2 T.\n\n"
        "## Acceptance Criteria\n\n"
        "- `python scripts/verify.py` exits 0 (`magnetic-flux` PASS).\n",
        encoding="utf-8",
    )

    (repo / "ops").mkdir(parents=True, exist_ok=True)
    (repo / "ops" / "STATUS.md").write_text("# Status\n", encoding="utf-8")
    (repo / "ops" / "KANBAN.md").write_text("# Kanban\n", encoding="utf-8")
    (repo / "ops" / "JOURNAL.md").write_text("# Journal\n\n| Timestamp | Actor | Action | Details |\n|---|---|---|---|\n", encoding="utf-8")
    (repo / "ops" / "STATS.md").write_text("# Stats\n", encoding="utf-8")
    (repo / "ops" / "agent_metrics.yaml").write_text("tasks: []\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".tool-out/\n.supervisor/\n__pycache__/\n", encoding="utf-8")

    _git(repo, "init", "-b", "master")
    _git(repo, "config", "user.name", "Test Engineer")
    _git(repo, "config", "user.email", "engineer@example.com")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "chore: initial beech-wood transformer project")
    return repo


class GenericHarnessTests(unittest.TestCase):
    def test_beech_wood_core_fails_verify_and_out_view_reads_spilled_log(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            beech_core = {
                "material": "beech-wood",
                "relative_permeability": 1.0,
                "design_flux_wb": 0.004,
                "max_flux_density_t": 1.2,
                "cross_section_m2": 0.001,
            }
            repo = _create_transformer_repo(Path(td), initial_core=beech_core)
            self.assertFalse((repo / "package.json").exists())
            self.assertFalse((repo / "src").exists())

            proc = subprocess.run(
                [sys.executable, str(repo / "scripts" / "verify.py")],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("[VERIFY-OUT]", proc.stdout)
            self.assertIn("status=FAIL", proc.stdout)
            self.assertIn("[FAIL] magnetic-flux", proc.stdout)
            self.assertIn("beech-wood", proc.stdout)

            out_files = list((repo / ".tool-out").glob("verify-*.out"))
            self.assertEqual(len(out_files), 1)

            view = subprocess.run(
                [sys.executable, str(repo / "scripts" / "out-view.py"), "errors", "latest:verify"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(view.returncode, 0, view.stdout + view.stderr)
            self.assertIn("cross_section_m2=0.001000", view.stdout)

    def test_post_edit_check_runs_domain_verifier_on_design_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            beech_core = {
                "material": "beech-wood",
                "relative_permeability": 1.0,
                "design_flux_wb": 0.004,
                "max_flux_density_t": 1.2,
                "cross_section_m2": 0.001,
            }
            repo = _create_transformer_repo(Path(td), initial_core=beech_core)

            fail_proc = subprocess.run(
                [
                    sys.executable,
                    str(repo / "scripts" / "post-edit-check.py"),
                    "--repo-root",
                    str(repo),
                    "--file",
                    "design/core.json",
                ],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(fail_proc.returncode, 0)
            self.assertIn("[IDE-CHECK FAIL]", fail_proc.stdout)
            self.assertIn("magnetic-flux", fail_proc.stdout)

            # Fix core design to laminated silicon steel with adequate cross-section
            valid_core = {
                "material": "silicon-steel-m19",
                "relative_permeability": 4000.0,
                "design_flux_wb": 0.004,
                "max_flux_density_t": 1.2,
                "cross_section_m2": 0.004,
            }
            (repo / "design" / "core.json").write_text(json.dumps(valid_core, indent=2) + "\n", encoding="utf-8")

            pass_proc = subprocess.run(
                [
                    sys.executable,
                    str(repo / "scripts" / "post-edit-check.py"),
                    "--repo-root",
                    str(repo),
                    "--file",
                    "design/core.json",
                ],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(pass_proc.returncode, 0)
            self.assertIn("[IDE-CHECK PASS]", pass_proc.stdout)
            self.assertIn("magnetic-flux OK", pass_proc.stdout)

    def test_guard_blocks_tampering_with_domain_verifier_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            beech_core = {
                "material": "beech-wood",
                "relative_permeability": 1.0,
                "design_flux_wb": 0.004,
                "max_flux_density_t": 1.2,
                "cross_section_m2": 0.001,
            }
            repo = _create_transformer_repo(Path(td), initial_core=beech_core)
            ledger_dir = repo / ".supervisor" / "ledger"

            # On task branch: tampering with tools/ or harness.json is BLOCKED
            for forbidden in ("tools/check_magnetic_flux.py", "harness.json"):
                res = HOOK.check_pre_tool_use(
                    {"tool_name": "write_file", "tool_input": {"file_path": str(repo / forbidden)}},
                    root=repo,
                    ledger_dir=ledger_dir,
                    branch=f"task/{TASK_ID}",
                )
                self.assertIsNotNone(res, f"Expected edit to {forbidden} to be blocked")
                self.assertEqual(res.get("decision"), "block")

            # Deleting domain verifier via shell is BLOCKED
            shell_rm = HOOK.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": "rm tools/check_magnetic_flux.py"}},
                root=repo,
                ledger_dir=ledger_dir,
                branch=f"task/{TASK_ID}",
            )
            self.assertIsNotNone(shell_rm)
            self.assertEqual(shell_rm.get("decision"), "block")

            # Running domain verifier via shell is ALLOWED
            shell_run = HOOK.check_pre_tool_use(
                {"tool_name": "run_shell_command", "tool_input": {"command": "python tools/check_magnetic_flux.py design/core.json"}},
                root=repo,
                ledger_dir=ledger_dir,
                branch=f"task/{TASK_ID}",
            )
            self.assertIsNone(shell_run)

            # Editing deliverable design/core.json on master BEFORE claim is BLOCKED
            on_master = HOOK.check_pre_tool_use(
                {"tool_name": "write_file", "tool_input": {"file_path": str(repo / "design" / "core.json")}},
                root=repo,
                ledger_dir=ledger_dir,
                branch="master",
            )
            self.assertIsNotNone(on_master)
            self.assertEqual(on_master.get("decision"), "block")

            # Editing deliverable design/core.json on task/<id> is ALLOWED
            on_task = HOOK.check_pre_tool_use(
                {"tool_name": "write_file", "tool_input": {"file_path": str(repo / "design" / "core.json")}},
                root=repo,
                ledger_dir=ledger_dir,
                branch=f"task/{TASK_ID}",
            )
            self.assertIsNone(on_task)

    def test_full_claim_verify_submit_flow_without_package_json_or_npm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            beech_core = {
                "material": "beech-wood",
                "relative_permeability": 1.0,
                "design_flux_wb": 0.004,
                "max_flux_density_t": 1.2,
                "cross_section_m2": 0.001,
            }
            repo = _create_transformer_repo(Path(td), initial_core=beech_core)
            _git(repo, "config", "core.hooksPath", "scripts/githooks")

            # 1. Claim READY task on clean master
            claim = subprocess.run(
                [sys.executable, str(repo / "scripts" / "task-cli.py"), "--repo-root", str(repo), "claim", TASK_ID],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(claim.returncode, 0, claim.stdout + claim.stderr)
            self.assertEqual(_git(repo, "branch", "--show-current").stdout.strip(), f"task/{TASK_ID}")

            # 2. Attempting to submit invalid beech-wood design MUST fail verify gate
            bad_submit = subprocess.run(
                [
                    sys.executable,
                    str(repo / "scripts" / "task-cli.py"),
                    "--repo-root",
                    str(repo),
                    "submit",
                    TASK_ID,
                    "--summary",
                    "Keep beech wood core",
                    "--sources",
                    "inputs/assignment.md",
                    "--traceability",
                    "Scope#1 :: design/core.json :: tools/check_magnetic_flux.py (fails on wood)",
                ],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertNotEqual(bad_submit.returncode, 0)
            self.assertEqual(_git(repo, "branch", "--show-current").stdout.strip(), f"task/{TASK_ID}")

            # 3. Fix design/core.json -> submit runs python scripts/verify.py (no npm!) + pre-commit hook -> clean master
            valid_core = {
                "material": "silicon-steel-m19",
                "relative_permeability": 4000.0,
                "design_flux_wb": 0.004,
                "max_flux_density_t": 1.2,
                "cross_section_m2": 0.004,
            }
            (repo / "design" / "core.json").write_text(json.dumps(valid_core, indent=2) + "\n", encoding="utf-8")

            ok_submit = subprocess.run(
                [
                    sys.executable,
                    str(repo / "scripts" / "task-cli.py"),
                    "--repo-root",
                    str(repo),
                    "submit",
                    TASK_ID,
                    "--summary",
                    "Replace beech wood with silicon steel core sized to 0.004 m^2",
                    "--sources",
                    "inputs/assignment.md",
                    "--traceability",
                    "Scope#1 :: design/core.json :: tools/check_magnetic_flux.py (PASS B=1.000T <= 1.200T)",
                ],
                cwd=str(repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(ok_submit.returncode, 0, ok_submit.stdout + ok_submit.stderr)
            self.assertEqual(_git(repo, "branch", "--show-current").stdout.strip(), "master")

            log = _git(repo, "log", f"task/{TASK_ID}", "-n", "3", "--pretty=%s").stdout
            self.assertIn(f"task({TASK_ID})[code]:", log)
            self.assertIn(f"task({TASK_ID})[ops]:", log)
            code_files = _git(repo, "show", "--name-only", "--pretty=", f"task/{TASK_ID}~1").stdout
            self.assertIn("design/core.json", code_files)

    def test_harness_config_defaults_and_custom_manifest_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # A) Custom manifest without package.json -> resolves to python scripts/verify.py
            repo = _create_transformer_repo(
                Path(td),
                initial_core={"material": "silicon-steel", "relative_permeability": 4000, "design_flux_wb": 0.004, "max_flux_density_t": 1.2, "cross_section_m2": 0.004},
            )
            cfg = hc.load_harness_config(repo)
            self.assertTrue(cfg.has_manifest)
            self.assertEqual(cfg.domain, "electrical-engineering")
            self.assertTrue(cfg.is_deliverable_path("design/core.json"))
            self.assertFalse(cfg.is_deliverable_path("src/Foo.cls"))
            self.assertTrue(cfg.needs_full_verify("design/core.json"))
            self.assertFalse(cfg.needs_full_verify("docs/README.md"))
            cmd = cfg.resolve_verify_command()
            self.assertTrue(cmd[-1].replace("\\", "/").endswith("scripts/verify.py"))

            # B) Legacy minimal repo with package.json (no harness.json) -> resolves to npm run verify
            legacy = Path(td) / "legacy-npm-repo"
            legacy.mkdir(parents=True, exist_ok=True)
            (legacy / "package.json").write_text('{"scripts":{"verify":"node -e \\"process.exit(0)\\""}}\n', encoding="utf-8")
            legacy_cfg = hc.load_harness_config(legacy)
            self.assertFalse(legacy_cfg.has_manifest)
            legacy_cmd = legacy_cfg.resolve_verify_command()
            self.assertIn("verify", legacy_cmd)
            self.assertIn("npm", Path(legacy_cmd[0]).name.lower())

    def test_post_edit_check_surfaces_missing_meta_xml_warning(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("post_edit_check_mod", SCRIPTS_DIR / "post-edit-check.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        rel = Path("src/main/default/classes/OrderApiTypes.cls")
        warn_out = "  warn src\\main\\default\\classes\\OrderApiTypes.cls:1  CT-META-001 — missing OrderApiTypes.cls-meta.xml\n  ✓ All 1 files are syntactically valid"
        self.assertIn("OrderApiTypes.cls-meta.xml", mod._extract_meta_warning(warn_out, rel))
        self.assertEqual(mod._extract_meta_warning("✓ All 1 files are syntactically valid", rel), "")

    def test_post_edit_check_filter_to_file_uses_identifier_boundaries(self) -> None:
        from unittest import mock

        mod = _load_script_module("post_edit_check_r7a", "post-edit-check.py")

        unrelated_sfdx_out = (
            "MISSING_APEX_META src/main/default/classes/OrderServiceTest.cls (expected OrderServiceTest.cls-meta.xml)\n"
            "SFDX_DROPPED_CLASS src/main/default/classes/OrderServiceTest.cls (missing classes/OrderServiceTest.cls in converted output)"
        )
        related_sfdx_out = (
            "MISSING_APEX_META src/main/default/classes/OrderService.cls (expected OrderService.cls-meta.xml)\n"
            + unrelated_sfdx_out
        )

        # Prefix-overlapping class names must NOT match via raw substring
        self.assertFalse(mod._contains_identifier(unrelated_sfdx_out, "OrderService"))
        self.assertTrue(mod._contains_identifier(unrelated_sfdx_out, "OrderServiceTest"))
        self.assertTrue(mod._contains_identifier(related_sfdx_out, "OrderService"))

        # filter_relevant_lines keeps only OrderService lines, dropping OrderServiceTest lines
        filtered = mod.filter_relevant_lines(
            related_sfdx_out,
            "src/main/default/classes/OrderService.cls-meta.xml",
            "OrderService",
        )
        self.assertIn("OrderService.cls", filtered)
        self.assertNotIn("OrderServiceTest.cls", filtered)

        # End-to-end check_file: editing OrderService.cls-meta.xml while OrderServiceTest.cls-meta.xml is missing
        with mock.patch.object(mod, "run_cmd", return_value=(1, unrelated_sfdx_out)):
            ok, passed, failures = mod.check_file(
                Path("src/main/default/classes/OrderService.cls-meta.xml"),
                root=REPO_ROOT,
            )
        self.assertTrue(ok, f"Expected unrelated sibling pass, got failures={failures}")
        self.assertEqual(passed, ["sfdx layout OK (unrelated sibling pending)"])
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
