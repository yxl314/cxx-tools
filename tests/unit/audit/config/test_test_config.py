# -*- coding: utf-8 -*-
"""``[test]`` / ``[test_project]`` 配置解析与模型测试。"""

import tempfile
import unittest
from pathlib import Path

from cxx_tools.audit.config.model import TestConfig, TestProjectConfig, ToolsConfig
from cxx_tools.audit.config.parse import load_config
from cxx_tools.common.errors import ConfigError
from tests.support.audit.project import (load_config_text, prepare_project,
                                         temp_project, write_text)

BASE = '[project]\nname = "demo"\nroot = "."\nbuild_system = "cmake"\n'


class TestTestConfigParse(unittest.TestCase):
    """[test] 段的框架、字段组合与默认值。"""

    def test_absent_test_section_is_not_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(Path(tmp), BASE)
        self.assertFalse(cfg.test.configured)
        self.assertEqual(cfg.test.framework, "")
        self.assertIsNone(cfg.test_project)

    def test_framework_is_required_when_test_table_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + "[test]\n")

    def test_unknown_framework_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[test]\nframework = "mystery"\n')

    def test_qtest_requires_executables(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[test]\nframework = "qtest"\n')

    def test_qtest_rejects_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[test]\nframework = "qtest"\n'
                    'executables = ["tst_a"]\ncommands = [["tst_a"]]\n')

    def test_custom_requires_commands_and_rejects_executables(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[test]\nframework = "custom"\n')
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[test]\nframework = "custom"\n'
                    'executables = ["tst_a"]\n'
                    'commands = [["tst_a"]]\n')

    def test_custom_rejects_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[test]\nframework = "custom"\n'
                    'args = ["-v"]\ncommands = [["tst_a"]]\n')

    def test_ctest_rejects_executables_and_commands(self):
        for body in (
                '[test]\nframework = "ctest"\nexecutables = ["tst_a"]\n',
                '[test]\nframework = "ctest"\ncommands = [["tst_a"]]\n'):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConfigError):
                    load_config_text(Path(tmp), BASE + body)

    def test_ctest_allows_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + '[test]\nframework = "ctest"\nargs = ["-j2"]\n')
        self.assertEqual(cfg.test.args, ["-j2"])

    def test_framework_none_rejects_test_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[test]\nframework = "none"\n'
                    'executables = ["tst_a"]\n')

    def test_qtest_full_config_parses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_project(Path(tmp))
            write_text(root / "audit.toml", BASE + (
                '[reports]\ndir = "out"\n\n'
                '[test]\nframework = "qtest"\n'
                'executables = ["tst_*", "bin/tst_extra"]\n'
                'args = ["-v1"]\n'
                'cwd = "src"\n'
                'env = { ASAN_OPTIONS = "detect_leaks=0" }\n'))
            cfg = load_config(root / "audit.toml")
        self.assertTrue(cfg.test.configured)
        self.assertEqual(cfg.test.framework, "qtest")
        self.assertEqual(cfg.test.executables,
                         ["tst_*", "bin/tst_extra"])
        self.assertEqual(cfg.test.args, ["-v1"])
        self.assertEqual(cfg.test.cwd, (root / "src").resolve())
        self.assertEqual(cfg.test.env, {"ASAN_OPTIONS": "detect_leaks=0"})
        self.assertEqual(cfg.test.report_asan,
                         (root / "out" / "test-asan.txt").resolve())
        self.assertEqual(cfg.test.report_ubsan,
                         (root / "out" / "test-ubsan.txt").resolve())

    def test_optional_cwd_empty_means_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + '[test]\nframework = "qtest"\n'
                'executables = ["tst_a"]\ncwd = ""\n')
        self.assertIsNone(cfg.test.cwd)

    def test_env_rejects_non_string_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[test]\nframework = "qtest"\n'
                    'executables = ["tst_a"]\nenv = { ASAN_OPTIONS = 1 }\n')

    def test_commands_parse_string_and_argv_forms(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + '[test]\nframework = "custom"\n'
                'commands = [["tst_a", "-v"], "tst_b --fast"]\n')
        self.assertEqual(cfg.test.commands,
                         [["tst_a", "-v"], "tst_b --fast"])

    def test_test_config_default_reports_use_reports_dir(self):
        # 模型默认值；解析路径只受 [reports].dir 影响（上面的 full config 覆盖）。
        self.assertEqual(TestConfig().report_asan,
                         Path("reports/test-asan.txt"))
        self.assertEqual(TestConfig().report_ubsan,
                         Path("reports/test-ubsan.txt"))


class TestTestReportPaths(unittest.TestCase):
    """[test].report_asan / report_ubsan 可配置，缺省仍从 [reports].dir 推导。"""

    def _body(self, test_extra="", before=""):
        """构造带 [test] 的配置；test_extra 追加在 [test] 表内。"""
        return BASE + before + (
            '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
        ) + test_extra

    def test_custom_relative_paths_resolve_from_project_root(self):
        with temp_project() as root:
            cfg = load_config_text(root, self._body(
                'report_asan = "logs/custom-asan.txt"\n'))
        self.assertEqual(cfg.test.report_asan,
                         (root / "logs" / "custom-asan.txt").resolve())
        # 只配置了一个时，另一个仍按 [reports].dir 缺省。
        self.assertEqual(cfg.test.report_ubsan,
                         (root / "reports" / "test-ubsan.txt").resolve())

    def test_custom_absolute_path_is_used_as_is(self):
        with temp_project() as root:
            absolute = root / "elsewhere" / "asan.txt"
            # TOML 基本字符串里反斜杠必须转义，Windows 绝对路径直接插入会
            # 被当成非法 unicode escape。
            literal = str(absolute).replace("\\", "\\\\")
            cfg = load_config_text(root, self._body(
                'report_asan = "{0}"\n'.format(literal)))
        self.assertEqual(cfg.test.report_asan, absolute)

    def test_empty_values_fall_back_to_reports_dir(self):
        with temp_project() as root:
            cfg = load_config_text(root, self._body(
                'report_asan = ""\nreport_ubsan = ""\n',
                before='[reports]\ndir = "out"\n'))
        self.assertEqual(cfg.test.report_asan,
                         (root / "out" / "test-asan.txt").resolve())
        self.assertEqual(cfg.test.report_ubsan,
                         (root / "out" / "test-ubsan.txt").resolve())

    def test_reports_dir_default_without_test_section(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, BASE + '[reports]\ndir = "out"\n')
        self.assertEqual(cfg.test.report_asan,
                         (root / "out" / "test-asan.txt").resolve())
        self.assertEqual(cfg.test.report_ubsan,
                         (root / "out" / "test-ubsan.txt").resolve())


class TestTestProjectParse(unittest.TestCase):
    """[test_project] 段与跨段约束。"""

    def test_test_project_requires_test_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[test_project]\nsource_dir = "tests"\n')

    def test_test_project_rejected_for_framework_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[test]\nframework = "none"\n'
                    '[test_project]\nsource_dir = "tests"\n')

    def test_bad_build_system_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[test]\nframework = "qtest"\n'
                    'executables = ["tst_a"]\n'
                    '[test_project]\nbuild_system = "make"\n')

    def test_build_system_inherited_from_main_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            write_text(Path(tmp) / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(Path(tmp), BASE + (
                '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
                '[test_project]\nsource_dir = "tests"\n'))
        self.assertEqual(cfg.test_project.build_system, "cmake")
        # project_file 与 project.project_file 一致：相对项目根解析并保存绝对
        # 路径，显式配置与自动推导都不相对 source_dir。
        self.assertEqual(cfg.test_project.project_file,
                         (Path(tmp) / "tests" / "CMakeLists.txt").resolve())
        self.assertEqual(cfg.test_project.build_dir,
                         (Path(tmp) / "build" / "audit-tests").resolve())

    def test_qmake_project_file_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "tests" / "demo_tests.pro",
                       "TEMPLATE = app\n")
            cfg = load_config_text(root, BASE + (
                '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
                '[test_project]\nsource_dir = "tests"\n'
                'build_system = "qmake"\n'))
        self.assertEqual(cfg.test_project.build_system, "qmake")
        self.assertEqual(cfg.test_project.project_file,
                         (root / "tests" / "demo_tests.pro").resolve())

    def test_qmake_multiple_pro_files_leave_project_file_unset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "tests" / "a.pro", "TEMPLATE = app\n")
            write_text(root / "tests" / "b.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, BASE + (
                '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
                '[test_project]\nsource_dir = "tests"\n'
                'build_system = "qmake"\n'))
        self.assertIsNone(cfg.test_project.project_file)

    def test_explicit_test_project_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_project(Path(tmp))
            cfg = load_config_text(root, BASE + (
                '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
                '[test_project]\nsource_dir = "test/"\n'
                'build_system = "cmake"\nproject_file = "TestMain.txt"\n'
                'build_dir = "build/test-project"\n'
                'configure_args = ["-DBUILD_TESTING=ON"]\n'))
        self.assertEqual(cfg.test_project.source_dir,
                         (root / "test").resolve())
        # 显式 project_file 相对项目根，而不是相对 source_dir（"test/"）。
        self.assertEqual(cfg.test_project.project_file,
                         (root / "TestMain.txt").resolve())
        self.assertEqual(cfg.test_project.build_dir,
                         (root / "build" / "test-project").resolve())
        self.assertEqual(cfg.test_project.configure_args,
                         ["-DBUILD_TESTING=ON"])

    def test_explicit_project_file_is_root_relative_for_qmake(self):
        # 显式入口相对项目根（"tests/custom.pro"），而不是相对 source_dir
        # （否则会变成 tests/tests/custom.pro）。
        with temp_project() as root:
            write_text(root / "tests" / "custom.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, BASE + (
                '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
                '[test_project]\nsource_dir = "tests"\n'
                'build_system = "qmake"\nproject_file = "tests/custom.pro"\n'))
        self.assertEqual(cfg.test_project.project_file,
                         (root / "tests" / "custom.pro").resolve())

    def test_test_project_model_defaults(self):
        defaults = TestProjectConfig()
        self.assertEqual(defaults.source_dir, Path("tests"))
        self.assertEqual(defaults.build_system, "cmake")
        # 入口文件由 parse 按项目根/构建系统推导；None 表示需要显式配置。
        self.assertIsNone(defaults.project_file)


class TestToolsCtest(unittest.TestCase):
    """[tools].ctest 默认值与覆盖。"""

    def test_default_ctest(self):
        self.assertEqual(ToolsConfig().ctest, "ctest")

    def test_explicit_ctest(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp), BASE + '[tools]\nctest = "/opt/ctest"\n')
        self.assertEqual(cfg.tools.ctest, "/opt/ctest")


if __name__ == "__main__":
    unittest.main()
