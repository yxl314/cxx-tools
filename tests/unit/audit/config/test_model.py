# -*- coding: utf-8 -*-
"""``cxx_tools.audit.config.model`` 的单元测试。"""

import dataclasses
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.config.model import (AsanConfig, CompatConfig, CpdConfig,
                                    ProjectConfig, ReportConfig, RunConfig,
                                    TidyConfig, ToolsConfig, UbsanConfig,
                                    ValgrindConfig)


class TestModel(unittest.TestCase):
    """配置模型的默认值与不可变性。"""

    def test_project_defaults_match_docs(self):
        cfg = ProjectConfig()
        self.assertEqual(cfg.build_system, "cmake")
        self.assertEqual(cfg.project_file, "CMakeLists.txt")
        self.assertEqual(cfg.target, "")
        self.assertEqual(cfg.qmake, "qmake")
        self.assertEqual(cfg.configure_args, [])

    def test_run_config_default_timeout_is_60(self):
        self.assertEqual(RunConfig().timeout_sec, 60)

    def test_tools_config_default_make_is_make(self):
        self.assertEqual(ToolsConfig().make, "make")

    def test_report_config_default_dir_is_reports(self):
        self.assertEqual(ReportConfig().dir, Path("reports"))

    def test_tidy_config_defaults(self):
        cfg = TidyConfig()
        self.assertEqual(cfg.clang_tidy, ["clang-tidy"])
        self.assertEqual(cfg.jobs, 4)
        self.assertTrue(cfg.fail_on_warnings)
        self.assertEqual(cfg.db_stale_policy, "warn")
        self.assertEqual(cfg.groups, {"common_bugs": True})

    def test_asan_config_enables_leak_detection_by_default(self):
        cfg = AsanConfig()
        self.assertIn("detect_leaks", cfg.checks)
        self.assertEqual(cfg.compiler, "clang++")

    def test_ubsan_config_is_enabled_by_default_and_defaults_to_undefined(self):
        cfg = UbsanConfig()
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.checks, ["undefined"])
        self.assertEqual(cfg.build_dir, Path("build/ubsan"))
        self.assertEqual(cfg.compiler, "clang++")
        self.assertIn("-fno-sanitize-recover=all", cfg.cxxflags)

    def test_valgrind_config_default_tool_is_memcheck(self):
        self.assertEqual(ValgrindConfig().tool, "memcheck")

    def test_compat_config_default_rules_are_documented(self):
        self.assertIn("nested_class", CompatConfig().rules)

    def test_cpd_config_default_min_tokens(self):
        self.assertEqual(CpdConfig().min_tokens, 70)

    def test_project_config_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            ProjectConfig().name = "other"

    def test_asan_config_inherits_lifecycle_fields(self):
        cfg = AsanConfig(timeout_sec=5, stop=["true"])
        self.assertEqual(cfg.timeout_sec, 5)
        self.assertEqual(cfg.stop, ["true"])


if __name__ == "__main__":
    unittest.main()
