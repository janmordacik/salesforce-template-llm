#!/usr/bin/env python3
"""Unit tests for scripts/validate-org.py (planning, staging, and command construction)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
MOD_PATH = ROOT / "scripts" / "validate-org.py"
SPEC = importlib.util.spec_from_file_location("validate_org", MOD_PATH)
assert SPEC and SPEC.loader
vorg = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = vorg
SPEC.loader.exec_module(vorg)


class ValidateOrgTests(unittest.TestCase):
    def _init_project(self, root: Path) -> None:
        (root / "sfdx-project.json").write_text(
            json.dumps({"packageDirectories": [{"path": "src", "default": True}], "sourceApiVersion": "65.0"}),
            encoding="utf-8",
        )
        (root / ".forceignore").write_text("**/__tests__/**\n", encoding="utf-8")
        classes = root / "src/main/default/classes"
        classes.mkdir(parents=True)
        (classes / "AccountSoqlSource.cls").write_text("public with sharing class AccountSoqlSource {}\n", encoding="utf-8")
        (classes / "AccountSoqlSource.cls-meta.xml").write_text("<ApexClass/>", encoding="utf-8")
        (classes / "AccountSoqlSourceTest.cls").write_text("@IsTest private class AccountSoqlSourceTest {}\n", encoding="utf-8")
        (classes / "AccountSoqlSourceTest.cls-meta.xml").write_text("<ApexClass/>", encoding="utf-8")

        lwc = root / "src/main/default/lwc/partyForm"
        (lwc / "__tests__").mkdir(parents=True)
        (lwc / "partyForm.js").write_text("export default class PartyForm {}\n", encoding="utf-8")
        (lwc / "partyForm.html").write_text("<template></template>\n", encoding="utf-8")
        (lwc / "__tests__/partyForm.test.js").write_text("test('x', () => {});\n", encoding="utf-8")

        stubs = root / "stubs"
        stubs.mkdir(parents=True)
        (stubs / "IntegrationStub.cls").write_text("public with sharing class IntegrationStub {}\n", encoding="utf-8")
        (stubs / "Exceptions.cls").write_text(
            "public with sharing class Exceptions { public class HttpCalloutFailedException extends Exception {} }\n",
            encoding="utf-8",
        )

    def test_skip_when_no_src_or_stubs_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_project(root)
            plan = vorg.plan_org_validation(
                root, requested_mode="changed", changed_paths=[], baseline_exists=False
            )
            self.assertEqual(plan.mode, "skip")

    def test_bootstrap_full_dry_run_when_baseline_missing_or_stubs_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_project(root)
            plan_no_base = vorg.plan_org_validation(
                root,
                requested_mode="changed",
                changed_paths=["src/main/default/classes/AccountSoqlSource.cls"],
                baseline_exists=False,
            )
            self.assertEqual(plan_no_base.mode, "full-dry-run")
            self.assertEqual(plan_no_base.test_level, "RunLocalTests")

            plan_stub = vorg.plan_org_validation(
                root,
                requested_mode="changed",
                changed_paths=["stubs/Exceptions.cls"],
                baseline_exists=True,
            )
            self.assertEqual(plan_stub.mode, "full-dry-run")
            self.assertEqual(plan_stub.test_level, "RunLocalTests")

    def test_scoped_dry_run_pairs_apex_test_and_lwc_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_project(root)
            plan = vorg.plan_org_validation(
                root,
                requested_mode="changed",
                changed_paths=[
                    "src/main/default/classes/AccountSoqlSource.cls",
                    "src/main/default/lwc/partyForm/partyForm.js",
                ],
                baseline_exists=True,
            )
            self.assertEqual(plan.mode, "scoped-dry-run")
            self.assertEqual(plan.test_level, "RunSpecifiedTests")
            self.assertEqual(plan.tests, ("AccountSoqlSourceTest",))
            self.assertEqual(
                plan.source_dirs,
                ("src/main/default/classes/AccountSoqlSource.cls", "src/main/default/lwc/partyForm"),
            )
            cmd = vorg.build_sf_command(plan, "devorg-sandbox")
            self.assertIn("--dry-run", cmd)
            self.assertIn("RunSpecifiedTests", cmd)
            self.assertIn("AccountSoqlSourceTest", cmd)

    def test_scoped_lwc_only_uses_no_test_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_project(root)
            plan = vorg.plan_org_validation(
                root,
                requested_mode="changed",
                changed_paths=["src/main/default/lwc/partyForm/partyForm.html"],
                baseline_exists=True,
            )
            self.assertEqual(plan.mode, "scoped-dry-run")
            self.assertEqual(plan.test_level, "NoTestRun")
            self.assertEqual(plan.tests, ())
            self.assertEqual(plan.source_dirs, ("src/main/default/lwc/partyForm",))

    def test_combined_staging_generates_stub_meta_xml_and_excludes_lwc_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            staging = Path(tmp) / "stage"
            root.mkdir()
            staging.mkdir()
            self._init_project(root)

            vorg.build_combined_staging(root, staging)
            self.assertTrue((staging / "src/main/default/classes/IntegrationStub.cls").exists())
            meta = staging / "src/main/default/classes/Exceptions.cls-meta.xml"
            self.assertTrue(meta.exists())
            self.assertIn("<apiVersion>65.0</apiVersion>", meta.read_text(encoding="utf-8"))
            self.assertTrue((staging / "src/main/default/lwc/partyForm/partyForm.js").exists())
            self.assertFalse((staging / "src/main/default/lwc/partyForm/__tests__").exists())

    def test_compact_sf_deploy_output_preserves_short_and_truncates_large(self) -> None:
        short_out = "Status: Succeeded\nPassing: 73\n"
        self.assertEqual(vorg.compact_sf_deploy_output(short_out, max_lines=80), short_out)

        big_lines = [f"row {i}" for i in range(150)]
        compacted = vorg.compact_sf_deploy_output("\n".join(big_lines), max_lines=40)
        self.assertIn("row 0", compacted)
        self.assertIn("row 149", compacted)
        self.assertIn("truncated 110 middle output line(s)", compacted)
        self.assertLessEqual(len(compacted.splitlines()), 42)

    def test_hash_cache_blocks_duplicate_calls_without_invoking_sf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_project(root)
            plan = vorg.plan_org_validation(
                root,
                requested_mode="changed",
                changed_paths=["src/main/default/classes/AccountSoqlSource.cls"],
                baseline_exists=True,
            )
            calls: list[list[str]] = []

            def fake_runner(cmd: list[str], cwd: Path, verbose: bool) -> tuple[int, str]:
                calls.append(cmd)
                return 1, "Test Failures [1]\n• AccountSoqlSourceTest.boom: line 12\n"

            rc1 = vorg.execute_plan(
                plan,
                org_alias="devorg-sandbox",
                root=root,
                cooldown_sec=60,
                runner=fake_runner,
                now_fn=lambda: 1000.0,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc1, 1)
            self.assertEqual(len(calls), 1)

            # Second identical run with no code edit -> 0 sf calls, immediate cached FAIL
            rc2 = vorg.execute_plan(
                plan,
                org_alias="devorg-sandbox",
                root=root,
                cooldown_sec=60,
                runner=fake_runner,
                now_fn=lambda: 1005.0,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc2, 1)
            self.assertEqual(len(calls), 1)

    def test_cooldown_waits_remaining_seconds_on_changed_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_project(root)
            plan = vorg.plan_org_validation(
                root,
                requested_mode="changed",
                changed_paths=["src/main/default/classes/AccountSoqlSource.cls"],
                baseline_exists=True,
            )
            calls: list[int] = []
            sleeps: list[float] = []

            def fake_runner(cmd: list[str], cwd: Path, verbose: bool) -> tuple[int, str]:
                calls.append(1)
                return 0, "Status: Succeeded\n"

            rc1 = vorg.execute_plan(
                plan,
                org_alias="devorg-sandbox",
                root=root,
                cooldown_sec=60,
                runner=fake_runner,
                now_fn=lambda: 2000.0,
                sleep_fn=sleeps.append,
            )
            self.assertEqual(rc1, 0)
            self.assertEqual(sleeps, [])

            # Modify the file and re-run 15s later -> must sleep 45s before calling sf
            cls_file = root / "src/main/default/classes/AccountSoqlSource.cls"
            cls_file.write_text("public with sharing class AccountSoqlSource { Integer x = 1; }\n", encoding="utf-8")

            rc2 = vorg.execute_plan(
                plan,
                org_alias="devorg-sandbox",
                root=root,
                cooldown_sec=60,
                runner=fake_runner,
                now_fn=lambda: 2015.0,
                sleep_fn=sleeps.append,
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(sleeps), 1)
            self.assertAlmostEqual(sleeps[0], 45.0, places=2)


if __name__ == "__main__":
    unittest.main()
