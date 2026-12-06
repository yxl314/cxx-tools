# -*- coding: utf-8 -*-
"""测试运行检查的配置预检与 dry-run。"""

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from cxx_tools.audit.config.validate import require_test_project
from cxx_tools.audit.preflight import check_config, print_plan
from cxx_tools.audit.registry import select_checks
from cxx_tools.common.errors import ConfigError
from tests.support.audit.project import load_config_text, write_text
from tests.support.audit.project import temp_project

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[asan]
[ubsan]
[debug]
"""

QTEST = BASE + """
[test]
framework = "qtest"
executables = ["tst_*"]
"""

CTEST = BASE + """
[test]
framework = "ctest"
"""

STANDALONE = QTEST + """
[test_project]
source_dir = "tests"
build_system = "cmake"
build_dir = "build/tests"
"""


def _all_tools_present(name, path=None):
    """假 which：任何工具都返回一个路径。"""
    return "/fake/{0}".format(name)


@unittest.skipIf(os.name == "nt",
                 "平台不适用: Windows 上 asan/ubsan 测试检查平台 SKIPPED")
class TestCheckConfig(unittest.TestCase):
    """预检只在测试已配置时校验测试相关路径与工具。"""

    def test_not_configured_test_check_passes_without_tools(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            # 没有 [test]：两项检查会 SKIPPED，预检不能用构建环境拦成错误。
            with mock.patch("cxx_tools.common.preflight.which",
                            return_value=None):
                check_config(cfg, "asan-test")

    def test_configured_qtest_with_tools_passes(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                check_config(cfg, "asan-test")
                check_config(cfg, "ubsan-test")

    def test_missing_cmake_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)

            def which(name, path=None):
                return None if name == "cmake" else "/fake/{0}".format(name)

            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=which):
                with self.assertRaises(ConfigError):
                    check_config(cfg, "asan-test")

    def test_missing_ctest_tool_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(root, CTEST)

            def which(name, path=None):
                return None if name == "ctest" else "/fake/{0}".format(name)

            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=which):
                with self.assertRaises(ConfigError):
                    check_config(cfg, "asan-test")

    def test_main_integrated_missing_project_file_is_config_error(self):
        with temp_project() as root:
            (root / "CMakeLists.txt").unlink()
            cfg = load_config_text(root, QTEST)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError):
                    check_config(cfg, "asan-test")

    def test_explicit_missing_cwd_is_config_error(self):
        body = QTEST.replace('executables = ["tst_*"]',
                             'executables = ["tst_*"]\ncwd = "missing"')
        with temp_project() as root:
            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError):
                    check_config(cfg, "asan-test")

    def test_standalone_missing_source_dir_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(root, STANDALONE)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError):
                    check_config(cfg, "asan-test")

    def test_standalone_missing_entry_is_config_error(self):
        with temp_project() as root:
            write_text(root / "tests" / "README.md", "no entry\n")
            cfg = load_config_text(root, STANDALONE)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError) as raised:
                    check_config(cfg, "asan-test")
        self.assertIn("project_file", str(raised.exception))

    def test_standalone_qmake_without_unique_pro_requires_project_file(self):
        body = STANDALONE.replace(
            '[test_project]\nsource_dir = "tests"\nbuild_system = "cmake"',
            '[test_project]\nsource_dir = "tests"\nbuild_system = "qmake"')
        with temp_project() as root:
            write_text(root / "tests" / "a.pro", "TEMPLATE = app\n")
            write_text(root / "tests" / "b.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError) as raised:
                    check_config(cfg, "asan-test")
        self.assertIn("project_file", str(raised.exception))

    def test_report_path_existing_directory_is_config_error(self):
        with temp_project() as root:
            (root / "reports").mkdir()
            cfg = load_config_text(
                root, QTEST + 'report_asan = "reports"\n')
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError):
                    check_config(cfg, "asan-test")

    def test_report_path_with_file_parent_is_config_error(self):
        with temp_project() as root:
            write_text(root / "blocked", "file\n")
            cfg = load_config_text(
                root, QTEST + 'report_asan = "blocked/asan.txt"\n')
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError):
                    check_config(cfg, "asan-test")

    def test_custom_report_path_with_creatable_parent_passes(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, QTEST + 'report_asan = "logs/asan.txt"\n')
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                check_config(cfg, "asan-test")
            self.assertFalse((root / "logs").exists())

    def test_test_project_file_outside_root_is_config_error(self):
        body = STANDALONE.replace(
            '[test_project]\nsource_dir = "tests"\nbuild_system = "cmake"',
            '[test_project]\nsource_dir = "tests"\nbuild_system = "cmake"\n'
            'project_file = "../outside/CMakeLists.txt"')
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                with self.assertRaises(ConfigError) as raised:
                    check_config(cfg, "asan-test")
        self.assertIn("outside project root", str(raised.exception))

    def test_standalone_with_entry_and_tools_passes(self):
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, STANDALONE)
            with mock.patch("cxx_tools.common.preflight.which",
                            side_effect=_all_tools_present):
                check_config(cfg, "asan-test")


class TestRequireTestProject(unittest.TestCase):
    """require_test_project 的路径边界校验。"""

    def test_source_dir_outside_project_is_config_error(self):
        body = STANDALONE.replace('source_dir = "tests"',
                                  'source_dir = "../outside-tests"')
        with temp_project() as root:
            cfg = load_config_text(root, body)
            with self.assertRaises(ConfigError):
                require_test_project(cfg)

    def test_build_dir_may_not_equal_source_dir(self):
        body = STANDALONE.replace('build_dir = "build/tests"',
                                  'build_dir = "tests"')
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, body)
            with self.assertRaises(ConfigError):
                require_test_project(cfg)

    def test_build_dir_outside_project_is_config_error(self):
        body = STANDALONE.replace('build_dir = "build/tests"',
                                  'build_dir = "../out"')
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, body)
            with self.assertRaises(ConfigError):
                require_test_project(cfg)


class TestDryRun(unittest.TestCase):
    """dry-run 不建目录、不写报告，只显示计划。"""

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 上测试检查平台 SKIPPED")
    def test_print_plan_shows_configured_framework(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            output = io.StringIO()
            with redirect_stdout(output):
                print_plan(cfg, "asan-test")
            text = output.getvalue()
            self.assertFalse((root / "build").exists())
            self.assertFalse((root / "reports").exists())
        self.assertIn("framework=qtest", text)
        self.assertIn("report=", text)

    def test_print_plan_marks_not_configured_as_skipped(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            output = io.StringIO()
            with redirect_stdout(output):
                print_plan(cfg, "asan-test")
            text = output.getvalue()
        self.assertIn("[dry-run] asan-test", text)
        self.assertIn("跳过", text)
        self.assertIn("[test]", text)

    def test_validate_callable_is_present_for_both_checks(self):
        self.assertTrue(callable(select_checks(["asan-test"])[0].validate))
        self.assertTrue(callable(select_checks(["ubsan-test"])[0].validate))


if __name__ == "__main__":
    unittest.main()
