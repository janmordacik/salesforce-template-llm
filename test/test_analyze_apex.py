#!/usr/bin/env python3
"""Unit tests for scripts/analyze-apex.py (changed-file scope, severity sort, cap)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
MOD_PATH = ROOT / "scripts" / "analyze-apex.py"
SPEC = importlib.util.spec_from_file_location("analyze_apex", MOD_PATH)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mod
SPEC.loader.exec_module(mod)


def _v(rule: str, sev: int, path: str, line: int, msg: str = "detail") -> dict:
    return {
        "rule": rule,
        "engine": "pmd",
        "severity": sev,
        "primaryLocationIndex": 0,
        "locations": [{"file": path, "startLine": line, "startColumn": 5}],
        "message": msg,
    }


class AnalyzeApexTests(unittest.TestCase):
    def test_sorts_by_severity_and_hides_low_by_default(self) -> None:
        violations = [
            _v("ApexDoc", 4, r"src\main\default\classes\Foo.cls", 10, "Missing doc"),
            _v("CyclomaticComplexity", 3, r"src\main\default\classes\OrderService.cls", 116, "Complexity 11"),
            _v("ApexCRUDViolation", 2, r"src\main\default\classes\Bar.cls", 22, "Validate CRUD"),
            _v("ApexUnitTestClassShouldHaveRunAs", 4, r"src\main\default\classes\FooTest.cls", 5, "Add runAs"),
        ]
        lines, blocking, counts = mod.summarize_violations(violations, threshold=3, include_low=False, max_items=50)
        self.assertEqual(blocking, 2)
        self.assertEqual(counts[2], 1)
        self.assertEqual(counts[3], 1)
        self.assertEqual(counts[4], 2)
        # High comes before Moderate; Low items are suppressed by default
        self.assertTrue(lines[0].startswith("[High] src/main/default/classes/Bar.cls:22:5 ApexCRUDViolation:"))
        self.assertTrue(lines[1].startswith("[Moderate] src/main/default/classes/OrderService.cls:116:5 CyclomaticComplexity:"))
        self.assertIn("2 blocking", lines[-1])
        self.assertIn("2 non-blocking (Low=2, Info=0; pass --include-low to list)", lines[-1])
        self.assertEqual(len(lines), 3)

    def test_include_low_and_max_items_truncates_cleanly(self) -> None:
        violations = [
            _v("ApexDoc", 4, f"src/main/default/classes/Class{i:02d}.cls", i + 1, "Missing doc")
            for i in range(12)
        ]
        violations.append(_v("CyclomaticComplexity", 3, "src/main/default/classes/OrderService.cls", 50, "Too complex"))

        lines, blocking, _ = mod.summarize_violations(violations, threshold=3, include_low=True, max_items=5)
        self.assertEqual(blocking, 1)
        # Top item MUST be Moderate, followed by 4 Low, then truncation notice, then summary
        self.assertTrue(lines[0].startswith("[Moderate]"))
        self.assertTrue(lines[4].startswith("[Low]"))
        self.assertIn("truncated: showing 5 of 13", lines[5])
        self.assertIn("1 blocking", lines[6])
        self.assertEqual(len(lines), 7)

    def test_build_sf_analyzer_cmd_includes_targets_and_json_output(self) -> None:
        out = Path("/tmp/results.json")
        cmd = mod.build_sf_analyzer_cmd(
            targets=["src/main/default/classes/OrderService.cls", "src/main/default/classes/OrderServiceTest.cls"],
            output_file=out,
        )
        self.assertIn("code-analyzer", cmd)
        self.assertIn("--workspace", cmd)
        self.assertIn("src", cmd)
        self.assertEqual(cmd.count("--target"), 2)
        self.assertIn("--output-file", cmd)
        self.assertIn(str(out), cmd)


if __name__ == "__main__":
    unittest.main()
