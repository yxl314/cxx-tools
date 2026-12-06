# -*- coding: utf-8 -*-
"""``cxx_tools.audit.config.model`` 的单元测试。"""

import dataclasses
import unittest
from pathlib import Path


from cxx_tools.audit.config.model import (AsanConfig, CompatConfig, CpdConfig,
                                    DebugConfig, ProjectConfig, ReportConfig,
                                    TestConfig, TestProjectConfig, TidyConfig,
                                    ToolsConfig, UbsanConfig)


class TestModel(unittest.TestCase):
    """配置模型的默认值与不可变性。"""

    def test_project_defaults_match_docs(self):
        cfg = ProjectConfig()
        self.assertEqual(cfg.build_system, "cmake")
        self.assertEqual(cfg.project_file, "CMakeLists.txt")
        self.assertEqual(cfg.target, "")
        self.assertEqual(cfg.qmake, "qmake")
        self.assertEqual(cfg.configure_args, [])

    def test_tools_config_default_make_is_make(self):
        self.assertEqual(ToolsConfig().make, "make")

    def test_project_config_default_jobs(self):
        self.assertEqual(ProjectConfig().jobs, 4)

    def test_project_config_default_timeout(self):
        # 构建/测试命令的默认超时；挂起的外部命令不会永久阻塞 audit。
        self.assertEqual(ProjectConfig().timeout_sec, 1800)

    def test_report_config_default_dir_is_reports(self):
        self.assertEqual(ReportConfig().dir, Path("reports"))

    def test_tidy_config_defaults(self):
        cfg = TidyConfig()
        self.assertEqual(cfg.clang_tidy, ["clang-tidy"])
        self.assertTrue(cfg.fail_on_warnings)
        self.assertEqual(cfg.db_stale_policy, "warn")
        self.assertEqual(cfg.groups, {"common_bugs": True})

    def test_asan_config_has_build_only_defaults(self):
        cfg = AsanConfig()
        self.assertEqual(cfg.build_dir, Path("build/asan"))
        self.assertEqual(cfg.compiler, "clang++")
        self.assertIn("-fsanitize=address", cfg.cxxflags)

    def test_ubsan_config_is_enabled_by_default_and_defaults_to_undefined(self):
        cfg = UbsanConfig()
        self.assertEqual(cfg.checks, ["undefined"])
        self.assertEqual(cfg.build_dir, Path("build/ubsan"))
        self.assertEqual(cfg.compiler, "clang++")
        self.assertIn("-fno-sanitize-recover=all", cfg.cxxflags)

    def test_debug_config_defaults_to_debug_build(self):
        cfg = DebugConfig()
        self.assertEqual(cfg.build_dir, Path("build/debug"))
        self.assertEqual(cfg.cxxflags, ["-g"])

    def test_compat_config_default_rules_are_documented(self):
        self.assertIn("nested_class", CompatConfig().rules)

    def test_cpd_config_default_min_tokens(self):
        self.assertEqual(CpdConfig().min_tokens, 70)

    def test_test_config_default_reports(self):
        cfg = TestConfig()
        self.assertFalse(cfg.configured)
        self.assertEqual(cfg.report_asan, Path("reports/test-asan.txt"))
        self.assertEqual(cfg.report_ubsan, Path("reports/test-ubsan.txt"))

    def test_test_project_default_entry_is_derived_by_parser(self):
        cfg = TestProjectConfig()
        self.assertEqual(cfg.source_dir, Path("tests"))
        self.assertEqual(cfg.build_dir, Path("build/audit-tests"))
        # 入口文件由 parse 按项目根/构建系统推导；模型层不写死相对路径。
        self.assertIsNone(cfg.project_file)

    def test_project_config_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            ProjectConfig().name = "other"


if __name__ == "__main__":
    unittest.main()
