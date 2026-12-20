#!/usr/bin/env python3
"""Unit tests for model runtime profiles, soft-limit watchdog, check-coverage Unknown pct,
and single-pass branch reviewer (`scripts/review-branch.py`).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import harness_config as hc  # noqa: E402


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRuntimeProfilesAndReview(unittest.TestCase):
    def test_safe_pct_handles_istanbul_unknown(self) -> None:
        cov = _load_script("check-coverage")
        self.assertEqual(cov._safe_pct({"total": 0, "covered": 0, "pct": "Unknown"}), 100.0)
        self.assertEqual(cov._safe_pct({"total": 10, "covered": 0, "pct": "Unknown"}), 0.0)
        self.assertEqual(cov._safe_pct({"total": 10, "covered": 8, "pct": 80}), 80.0)
        self.assertEqual(cov._safe_pct({"total": 10, "covered": 8, "pct": "82.5"}), 82.5)
        self.assertEqual(cov._safe_pct(None), 0.0)

    def test_model_runtime_profiles_scale_for_slow_architects(self) -> None:
        fast_dev = hc.resolve_model_runtime_profile("qwen3.8-177b-polystrata", role="developer")
        self.assertEqual(fast_dev.tier, "fast")
        self.assertEqual(fast_dev.max_wall_time, "30m")
        self.assertEqual(fast_dev.stream_max_lifetime_ms, 2_700_000)

        slow_rev = hc.resolve_model_runtime_profile("glm-5.3-architect", role="reviewer")
        self.assertEqual(slow_rev.tier, "slow-architect")
        self.assertEqual(slow_rev.max_wall_time, "45m")
        self.assertEqual(slow_rev.stream_max_lifetime_ms, 5_400_000)
        self.assertEqual(slow_rev.reviewer_max_turns, 20)

        slow_dev = hc.resolve_model_runtime_profile("glm-5.3-flash-3.0bit", role="developer")
        self.assertEqual(slow_dev.tier, "slow-architect")
        self.assertEqual(slow_dev.max_wall_time, "60m")
        self.assertGreater(slow_dev.soft_wall_time_sec, fast_dev.soft_wall_time_sec)

    def test_detect_reasoning_loop(self) -> None:
        rb = _load_script("review-branch")
        normal = "Checking OrderService.cls line 42. Checking OrderValidator.cls line 15. All criteria verified."
        self.assertFalse(rb.detect_reasoning_loop(normal, window=30, min_repeats=3))
        looped = "Wait let me re-check line 42 again and again. " * 6
        self.assertTrue(rb.detect_reasoning_loop(looped, window=30, min_repeats=3))

    def test_build_review_prompt_on_temp_repo(self) -> None:
        rb = _load_script("review-branch")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "init", "-b", "master"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            (root / "docs").mkdir()
            (root / "docs" / "spec.md").write_text("# Spec\nRule 1: keep it clean.\n", encoding="utf-8")
            (root / "src.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            subprocess.run(["git", "checkout", "-b", "develop/qwn_glm"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "checkout", "-b", "task/20261220010101"], cwd=root, check=True, capture_output=True)
            (root / "tasks" / "done").mkdir(parents=True)
            (root / "tasks" / "done" / "20261220010101-feature-ROOT-demo.md").write_text(
                "# Demo Task\n- state: PENDING_CHANGE\n", encoding="utf-8"
            )
            (root / "src.txt").write_text("hello world\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "task(20261220010101)[code]: demo"], cwd=root, check=True, capture_output=True)

            prompt, stats = rb.build_review_prompt(
                root,
                "20261220010101",
                "task/20261220010101",
                "develop/qwn_glm",
                ["docs/spec.md"],
                concise_reasoning=True,
            )
            self.assertIn("# Demo Task", prompt)
            self.assertIn("Rule 1: keep it clean.", prompt)
            self.assertIn("+hello world", prompt)
            self.assertIn("non-repetitive", prompt)
            self.assertGreater(stats["diff_chars"], 0)

    def test_format_vram_leak_warning_filters_wddm_double_count_and_flags_real_leaks(self) -> None:
        # 1. WDDM shared-surface double-count: dwm reports 4.39 GB, but Adapter total (29.39) - strata (27.78) - firefox (1.10) = 0.51 GB (< 1.5 GB)
        double_counted = [
            {"name": "_adapter", "pid": 0, "dedicated_gb": 29.39, "shared_gb": 33.54},
            {"name": "strata", "pid": 9152, "dedicated_gb": 27.78, "shared_gb": 33.19},
            {"name": "dwm", "pid": 2308, "dedicated_gb": 4.39, "shared_gb": 0.0},
            {"name": "firefox", "pid": 41400, "dedicated_gb": 1.10, "shared_gb": 0.18},
        ]
        warn = hc.format_vram_leak_warning(double_counted)
        self.assertNotIn("dwm.exe", warn)
        self.assertNotIn("PCIe spillover", warn)
        self.assertNotIn("install-vram-cleanup-task", warn)
        self.assertIn("firefox.exe", warn)
        self.assertIn("cleanup-vram.cmd", warn)

        # 2. Real leak (Adapter 31.0 - strata 25.0 = 6.0 GB unexplained, dwm 4.38 GB) -> warns accurately without auto-elevation
        real_leak = [
            {"name": "_adapter", "pid": 0, "dedicated_gb": 31.0, "shared_gb": 0.5},
            {"name": "strata", "pid": 9152, "dedicated_gb": 25.0, "shared_gb": 0.2},
            {"name": "dwm", "pid": 2308, "dedicated_gb": 4.38, "shared_gb": 0.0},
        ]
        warn_real = hc.format_vram_leak_warning(real_leak)
        self.assertIn("dwm.exe", warn_real)
        self.assertIn("4.38 GB", warn_real)
        self.assertFalse(hasattr(hc, "try_cleanup_dwm_if_elevated"))


if __name__ == "__main__":
    unittest.main()
