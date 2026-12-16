# -*- coding: utf-8 -*-
"""common/test_project 的单元测试：统一解析、默认值与路径边界。"""

from pathlib import Path
import os
import shutil
import tempfile
import unittest


from cxx_tools.common import test_project
from cxx_tools.common.config import Reader
from cxx_tools.common.errors import ConfigError


class _TestProjectCase(unittest.TestCase):
    """提供临时项目根与常用目录布局。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.main_build = self.root / "build"
        self.tests = self.root / "tests"

    def tearDown(self):
        self._tmp.cleanup()

    def _tests_dir(self, project_file="CMakeLists.txt"):
        """创建测试源码目录与入口文件。

        Args:
            project_file (str | None): 入口文件名；None 表示不创建。

        Returns:
            Path: 测试源码目录。
        """
        if not self.tests.is_dir():
            self.tests.mkdir()
        if project_file is not None:
            (self.tests / project_file).write_text(
                "project(t CXX)\n", encoding="utf-8")
        return self.tests

    def _parse(self, table, protected=()):
        return test_project.parse_test_project(
            {"test_project": table}, str(self.root), str(self.main_build),
            list(protected))


class TestParseTestProject(_TestProjectCase):
    """[test_project] 的完整解析行为。"""

    def test_absent_returns_none(self):
        self.assertIsNone(test_project.parse_test_project(
            {}, str(self.root), str(self.main_build)))

    def test_defaults(self):
        self._tests_dir()
        parsed = self._parse({})
        self.assertEqual(str(self.tests), parsed.source_dir)
        self.assertEqual(str(self.root / "build-tests"), parsed.build_dir)
        self.assertEqual("cmake", parsed.build_system)
        self.assertEqual(str(self.tests / "CMakeLists.txt"),
                         parsed.project_file)
        self.assertEqual((), parsed.configure_args)
        self.assertEqual((), parsed.build_args)
        self.assertEqual((), parsed.clean_paths)
        self.assertEqual(
            {"source_dir": str(self.tests),
             "build_dir": str(self.root / "build-tests"),
             "build_system": "cmake",
             "project_file": str(self.tests / "CMakeLists.txt"),
             "configure_args": [], "build_args": [], "clean_paths": []},
            parsed.as_dict())

    def test_blank_paths_use_defaults(self):
        self._tests_dir()
        parsed = self._parse({"source_dir": "  ", "build_dir": ""})
        self.assertEqual(str(self.tests), parsed.source_dir)
        self.assertEqual(str(self.root / "build-tests"), parsed.build_dir)

    def test_explicit_values_are_root_relative(self):
        tests = self._tests_dir()
        nested = tests / "unit"
        nested.mkdir()
        (nested / "CMakeLists.txt").write_text("project(t)\n",
                                               encoding="utf-8")
        parsed = self._parse({
            "source_dir": "tests",
            "build_dir": "build/unit-tests",
            "project_file": "tests/unit/CMakeLists.txt",
            "configure_args": ["-DCMAKE_BUILD_TYPE=Debug"],
            "build_args": ["--", "-k"],
            "clean_paths": ["build/scratch"],
        })
        self.assertEqual(str(nested / "CMakeLists.txt"), parsed.project_file)
        self.assertEqual(str(self.root / "build" / "unit-tests"),
                         parsed.build_dir)
        self.assertEqual(("-DCMAKE_BUILD_TYPE=Debug",), parsed.configure_args)
        self.assertEqual(("--", "-k"), parsed.build_args)
        self.assertEqual((str(self.root / "build" / "scratch"),),
                         parsed.clean_paths)

    def test_build_system_auto_from_project_file_name(self):
        tests = self._tests_dir()
        (self.tests / "CMakeLists.txt").unlink()
        (tests / "tests.pro").write_text("TEMPLATE = app\n",
                                         encoding="utf-8")
        parsed = self._parse({"project_file": "tests/tests.pro"})
        self.assertEqual("qmake", parsed.build_system)
        self.assertEqual(str(tests / "tests.pro"), parsed.project_file)

    def test_build_system_auto_detects_qmake(self):
        tests = self._tests_dir()
        (tests / "CMakeLists.txt").unlink()
        (tests / "tests.pro").write_text("TEMPLATE = app\n",
                                         encoding="utf-8")
        self.assertEqual("qmake", self._parse({}).build_system)

    def test_build_system_auto_rejects_both_entries(self):
        self._tests_dir()
        (self.tests / "tests.pro").write_text("TEMPLATE = app\n",
                                              encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._parse({})

    def test_build_system_auto_rejects_no_entry(self):
        self._tests_dir(project_file=None)
        with self.assertRaises(ConfigError):
            self._parse({})

    def test_explicit_auto_and_explicit_build_system(self):
        self._tests_dir()
        self.assertEqual("cmake", self._parse({"build_system": "auto"}).build_system)
        self.assertEqual("cmake", self._parse(
            {"build_system": " CMake "}).build_system)

    def test_rejects_invalid_build_system(self):
        self._tests_dir()
        with self.assertRaises(ConfigError):
            self._parse({"build_system": "meson"})

    def test_rejects_project_file_mismatching_build_system(self):
        self._tests_dir()
        (self.tests / "tests.pro").write_text("TEMPLATE = app\n",
                                              encoding="utf-8")
        for build_system, project_file in (
                ("cmake", "tests/tests.pro"),
                ("qmake", "tests/CMakeLists.txt")):
            with self.subTest(build_system=build_system):
                with self.assertRaises(ConfigError):
                    self._parse({"build_system": build_system,
                                 "project_file": project_file})

    def test_rejects_multiple_pro_files_without_project_file(self):
        tests = self._tests_dir()
        (tests / "CMakeLists.txt").unlink()
        (tests / "a.pro").write_text("TEMPLATE = app\n", encoding="utf-8")
        (tests / "b.pro").write_text("TEMPLATE = app\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._parse({"build_system": "qmake"})

    def test_rejects_missing_or_outside_source_dir(self):
        with self.assertRaises(ConfigError):
            self._parse({"source_dir": "missing"})
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        with self.assertRaises(ConfigError):
            self._parse({"source_dir": outside})
        os.symlink(outside, str(self.root / "tests-link"))
        with self.assertRaises(ConfigError):
            self._parse({"source_dir": "tests-link"})

    def test_rejects_project_file_outside_root(self):
        self._tests_dir()
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        path = Path(outside) / "CMakeLists.txt"
        path.write_text("project(t)\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._parse({"build_system": "cmake",
                         "project_file": str(path)})

    def test_build_dir_protected_and_boundary_rules(self):
        self._tests_dir()
        for build_dir in ("../outside", ".", "tests", "build"):
            with self.subTest(build_dir=build_dir):
                with self.assertRaises(ConfigError):
                    self._parse({"build_dir": build_dir})
        extra = self.root / "build-extra"
        with self.assertRaises(ConfigError):
            self._parse({"build_dir": "build-extra"},
                        protected=[(str(extra), "extra dir")])
        file_path = self.root / "build-file"
        file_path.write_text("x\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._parse({"build_dir": "build-file"})

    def test_rejects_clean_paths_outside_root_root_or_git(self):
        self._tests_dir()
        for clean_path in ("../outside", ".", ".git/objects"):
            with self.subTest(clean_path=clean_path):
                with self.assertRaises(ConfigError):
                    self._parse({"clean_paths": [clean_path]})

    def test_rejects_jobs_flag_in_build_args(self):
        self._tests_dir()
        for value in ("-j4", "-j", "--jobs", "--jobs=4"):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    self._parse({"build_args": [value]})

    def test_rejects_unknown_keys(self):
        self._tests_dir()
        with self.assertRaises(ConfigError):
            self._parse({"bad": 1})

    def test_rejects_non_table_test_project(self):
        with self.assertRaises(ConfigError):
            test_project.parse_test_project(
                {"test_project": []}, str(self.root), str(self.main_build))


class TestBuildEntryHelpers(unittest.TestCase):
    """主工程与测试工程共用的构建入口识别。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_detect_build_system(self):
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        self.assertEqual("cmake", test_project.detect_build_system(
            str(self.root)))
        (self.root / "CMakeLists.txt").unlink()
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        self.assertEqual("qmake", test_project.detect_build_system(
            str(self.root)))

    def test_detect_build_system_rejects_ambiguous_or_empty(self):
        with self.assertRaises(ConfigError):
            test_project.detect_build_system(str(self.root))
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        with self.assertRaises(ConfigError):
            test_project.detect_build_system(str(self.root))

    def test_resolve_project_file_from_explicit_value(self):
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        table = Reader({"project_file": "app.pro"}, "config")
        self.assertEqual(
            str(self.root / "app.pro"),
            test_project.resolve_project_file(
                table, str(self.root), str(self.root), "qmake"))
        table = Reader({"project_file": "missing.pro"}, "config")
        with self.assertRaises(ConfigError):
            test_project.resolve_project_file(
                table, str(self.root), str(self.root), "qmake")
        with self.assertRaises(ConfigError):
            test_project.resolve_project_file(
                Reader({"project_file": ""}, "config"),
                str(self.root), str(self.root), "cmake")

    def test_resolve_project_file_requires_single_entry(self):
        with self.assertRaises(ConfigError):
            test_project.resolve_project_file(
                Reader({}, "config"), str(self.root), str(self.root), "cmake")
        with self.assertRaises(ConfigError):
            test_project.resolve_project_file(
                Reader({}, "config"), str(self.root), str(self.root), "qmake")
        (self.root / "a.pro").write_text("SOURCES += a.cpp\n", encoding="utf-8")
        (self.root / "b.pro").write_text("SOURCES += b.cpp\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            test_project.resolve_project_file(
                Reader({}, "config"), str(self.root), str(self.root), "qmake")
        (self.root / "a.pro").unlink()
        self.assertEqual(
            str(self.root / "b.pro"),
            test_project.resolve_project_file(
                Reader({}, "config"), str(self.root), str(self.root), "qmake"))

    def test_checked_build_dir_rejects_escape_and_file(self):
        with self.assertRaises(ConfigError):
            test_project.checked_build_dir(
                "../outside", str(self.root), "build_dir",
                [(str(self.root), "project root")])
        target = self.root / "build-file"
        target.write_text("x\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            test_project.checked_build_dir(
                "build-file", str(self.root), "build_dir", [])


class TestNulPaths(_TestProjectCase):
    """含 NUL 的配置路径必须转成 ConfigError（V3 回归）。

    TOML 允许 ``\\u0000`` 转义；``os.path.realpath`` 对这种路径抛 ValueError，
    旧实现让 ``--check-config`` 以 traceback + 退出码 1 收场，而不是配置
    错误（退出码 2）。
    """

    def test_nul_build_dir_is_config_error(self):
        self._tests_dir()
        with self.assertRaises(ConfigError) as caught:
            self._parse({"build_dir": "a\u0000b"})
        self.assertIn("not a valid path", str(caught.exception))

    def test_nul_clean_path_is_config_error(self):
        self._tests_dir()
        with self.assertRaises(ConfigError) as caught:
            self._parse({"clean_paths": ["a\u0000b"]})
        self.assertIn("not a valid path", str(caught.exception))

    def test_nul_source_dir_is_config_error(self):
        with self.assertRaises(ConfigError):
            self._parse({"source_dir": "a\u0000b"})

    def test_checked_build_dir_nul_is_config_error(self):
        with self.assertRaises(ConfigError):
            test_project.checked_build_dir(
                "a\u0000b", str(self.root), "build_dir", [])


class TestCrossToolParity(unittest.TestCase):
    """cxx-ci 与 cxx-standardize 对同一份配置得到相同的规范化结果。"""

    def test_ci_and_standardize_parse_same_test_project_identically(self):
        from cxx_tools.ci import config as ci_config
        from cxx_tools.standardize import config as standardize_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CMakeLists.txt").write_text("project(main CXX)\n",
                                                 encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests" / "CMakeLists.txt").write_text(
                "project(t CXX)\n", encoding="utf-8")
            test_project_toml = (
                "[test_project]\n"
                'build_system = "cmake"\n'
                'source_dir = "tests"\n'
                'build_dir = "build/shared-tests"\n'
                'project_file = "tests/CMakeLists.txt"\n'
                'configure_args = ["-DCMAKE_BUILD_TYPE=Debug"]\n'
                'build_args = ["--", "-k"]\n'
                'clean_paths = ["build/shared-tests/scratch"]\n')
            ci_path = root / "ci.toml"
            ci_path.write_text(
                'build_dir = "build/shared"\n'
                '[project]\nroot = "."\n'
                '[test]\nframework = "ctest"\n' + test_project_toml,
                encoding="utf-8")
            standardize_path = root / "standardize.toml"
            standardize_path.write_text(
                '[project]\nroot = "."\n'
                '[standardize]\n'
                'build_dir = "build/shared"\n'
                'tidy = false\n'
                'auto_compile_commands = false\n' + test_project_toml,
                encoding="utf-8")
            ci_project = ci_config.load_config(str(ci_path))["test_project"]
            standardize_project = standardize_config.load_config(
                str(standardize_path))["test_project"]
            standardize_project.pop("build")
            self.assertEqual(ci_project, standardize_project)

    def test_default_build_dir_follows_tool_main_build_dir(self):
        from cxx_tools.common.test_project import parse_test_project

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            (root / "tests" / "CMakeLists.txt").write_text(
                "project(t CXX)\n", encoding="utf-8")
            table = {"test_project": {"source_dir": "tests"}}
            first = parse_test_project(
                table, str(root), str(root / "build" / "a"))
            second = parse_test_project(
                table, str(root), str(root / "build" / "b"))
            self.assertEqual(str(root / "build" / "a-tests"),
                             first.build_dir)
            self.assertEqual(str(root / "build" / "b-tests"),
                             second.build_dir)


if __name__ == "__main__":
    unittest.main()
