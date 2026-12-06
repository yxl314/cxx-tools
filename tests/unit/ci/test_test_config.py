# -*- coding: utf-8 -*-
"""ci/test_config 的单元测试。"""

from pathlib import Path
import os
import shutil
import tempfile
import unittest


from cxx_tools.ci import test_config
from cxx_tools.common.errors import ConfigError


class _TestConfigCase(unittest.TestCase):
    """提供临时项目根与主工程信息。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _main_info(self):
        return {"source": str(self.root),
                "build": str(self.root / "build")}

    def _tests_dir(self, project_file="CMakeLists.txt"):
        """创建测试工程目录与构建入口。

        Args:
            project_file (str): 入口文件名；``None`` 表示不创建入口。

        Returns:
            Path: 测试工程目录。
        """
        tests = self.root / "tests"
        tests.mkdir(exist_ok=True)
        if project_file is not None:
            (tests / project_file).write_text("project(t CXX)\n",
                                              encoding="utf-8")
        return tests


class TestParseTest(_TestConfigCase):
    """[test] 解析。"""

    def test_parse_test_absent_returns_none(self):
        self.assertIsNone(test_config.parse_test({}, str(self.root), "build"))

    def test_parse_test_custom_commands(self):
        parsed = test_config.parse_test(
            {"test": {"framework": "custom",
                      "commands": [["sh", "-c", "true"]]}},
            str(self.root), str(self.root / "build"))
        self.assertEqual(parsed["framework"], "custom")
        self.assertEqual(parsed["commands"], [["sh", "-c", "true"]])

    def test_parse_test_gtest_requires_executables(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test({"test": {"framework": "gtest"}},
                                   str(self.root), str(self.root / "build"))

    def test_parse_test_rejects_invalid_shapes(self):
        for data in ({"test": []}, {"test": {"bad": 1}}, {"test": {}},
                     {"test": {"framework": "bogus"}}):
            with self.assertRaises(ConfigError):
                test_config.parse_test(data, str(self.root), "build")

    def test_parse_test_none_rejects_cwd(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test(
                {"test": {"framework": "none", "cwd": "sub"}},
                str(self.root), "build")

    def test_parse_test_records_explicit_cwd(self):
        parsed = test_config.parse_test(
            {"test": {"framework": "custom",
                      "commands": [["sh", "-c", "true"]],
                      "cwd": "sub"}}, str(self.root), "build")
        self.assertTrue(parsed["cwd_explicit"])
        parsed = test_config.parse_test(
            {"test": {"framework": "custom",
                      "commands": [["sh", "-c", "true"]]}},
            str(self.root), "build")
        self.assertFalse(parsed["cwd_explicit"])

    def test_parse_test_rejects_cwd_outside_project_root(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test(
                {"test": {"framework": "custom",
                          "commands": [["sh", "-c", "true"]],
                          "cwd": "../outside"}}, str(self.root), "build")

    def test_parse_test_rejects_empty_executable(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test(
                {"test": {"framework": "gtest", "executables": [""]}},
                str(self.root), "build")

    def test_parse_test_rejects_recursive_glob_executables(self):
        """CI-7：文档声明不支持 ``**``，加载期必须报配置错误。"""
        for pattern in ("art/**/tst_x", "**/tst_*.exe", "build/**"):
            with self.subTest(pattern=pattern):
                with self.assertRaises(ConfigError):
                    test_config.parse_test(
                        {"test": {"framework": "gtest",
                                  "executables": [pattern]}},
                        str(self.root), "build")

    def test_parse_test_accepts_supported_glob_executables(self):
        parsed = test_config.parse_test(
            {"test": {"framework": "gtest",
                      "executables": ["build/tst_*", "build/tst_[ab].exe",
                                      "build/tst_?.exe"]}},
            str(self.root), "build")
        self.assertEqual(["build/tst_*", "build/tst_[ab].exe",
                          "build/tst_?.exe"], parsed["executables"])

    def test_parse_test_cwd_branches(self):
        test_config.parse_test(
            {"test": {"framework": "custom",
                      "commands": [["sh", "-c", "true"]],
                      "cwd": "sub"}}, str(self.root / "sub"), "build")
        # cwd 为空串/纯空白视同未设置，回退到该框架的默认工作目录。
        for blank in ("", "   "):
            with self.subTest(blank=blank):
                parsed = test_config.parse_test(
                    {"test": {"framework": "custom",
                              "commands": [["sh", "-c", "true"]],
                              "cwd": blank}}, str(self.root), "build")
                self.assertEqual(parsed["cwd"], str(self.root))
        test_project = {"build_dir": str(self.root / "build-tests")}
        parsed = test_config.parse_test(
            {"test": {"framework": "ctest"}}, str(self.root), "build",
            test_project)
        self.assertEqual(parsed["cwd"], str(self.root / "build-tests"))
        parsed = test_config.parse_test(
            {"test": {"framework": "gtest", "executables": ["build/app"]}},
            str(self.root), str(self.root / "build"))
        self.assertEqual(parsed["cwd"], str(self.root))

    def test_parse_test_rejects_invalid_framework_combinations(self):
        cases = [
            {"test": {"framework": "gtest"}},
            {"test": {"framework": "gtest", "executables": ["app"],
                      "commands": [["make"]]}},
            {"test": {"framework": "custom"}},
            {"test": {"framework": "custom",
                      "commands": [["make"]], "executables": ["app"]}},
            {"test": {"framework": "custom", "commands": [["make"]],
                      "args": ["-x"]}},
            {"test": {"framework": "ctest", "executables": ["app"]}},
            {"test": {"framework": "ctest", "commands": [["make"]]}},
            {"test": {"framework": "none", "args": ["-x"]}},
        ]
        for case in cases:
            with self.assertRaises(ConfigError):
                test_config.parse_test(case, str(self.root), "build")

    def test_parse_test_none_framework_without_settings(self):
        parsed = test_config.parse_test({"test": {"framework": "none"}},
                                        str(self.root), "build")
        self.assertEqual(parsed["framework"], "none")

    def test_parse_test_framework_outside_known_branches(self):
        from unittest import mock
        with mock.patch.object(
                test_config, "TEST_FRAMEWORKS",
                ("none", "ctest", "gtest", "qtest", "custom", "future")):
            parsed = test_config.parse_test(
                {"test": {"framework": "future"}},
                str(self.root), "build")
        self.assertEqual(parsed["framework"], "future")


class TestParseTestProject(_TestConfigCase):
    """[test_project] 到 cxx-ci 运行期字段的映射。"""

    def _parse(self, table):
        return test_config.parse_test_project(
            {"test_project": table}, str(self.root), self._main_info())

    def test_absent_returns_none(self):
        self.assertIsNone(test_config.parse_test_project(
            {}, str(self.root), self._main_info()))

    def test_defaults_are_root_relative(self):
        self._tests_dir()
        parsed = self._parse({})
        self.assertEqual(str(self.root / "tests"), parsed["source_dir"])
        self.assertEqual(str(self.root / "build-tests"), parsed["build_dir"])
        self.assertEqual("cmake", parsed["build_system"])
        self.assertEqual(str(self.root / "tests" / "CMakeLists.txt"),
                         parsed["project_file"])
        self.assertEqual([], parsed["configure_args"])
        self.assertEqual([], parsed["build_args"])
        self.assertEqual([], parsed["clean_paths"])

    def test_blank_paths_use_defaults(self):
        self._tests_dir()
        parsed = self._parse({"source_dir": "  ", "build_dir": ""})
        self.assertEqual(str(self.root / "tests"), parsed["source_dir"])
        self.assertEqual(str(self.root / "build-tests"), parsed["build_dir"])

    def test_project_file_is_relative_to_project_root(self):
        tests = self._tests_dir()
        nested = tests / "unit"
        nested.mkdir()
        (nested / "CMakeLists.txt").write_text("project(t CXX)\n",
                                               encoding="utf-8")
        parsed = self._parse({
            "build_system": "cmake",
            "project_file": "tests/unit/CMakeLists.txt"})
        self.assertEqual(str(nested / "CMakeLists.txt"),
                         parsed["project_file"])

    def test_build_system_auto_detects_qmake(self):
        self._tests_dir()
        (self.root / "tests" / "CMakeLists.txt").unlink()
        (self.root / "tests" / "tests.pro").write_text("TEMPLATE = app\n",
                                                       encoding="utf-8")
        parsed = self._parse({})
        self.assertEqual("qmake", parsed["build_system"])
        self.assertEqual(str(self.root / "tests" / "tests.pro"),
                         parsed["project_file"])

    def test_build_args_are_not_inherited_from_main_project(self):
        self._tests_dir()
        parsed = self._parse({"build_system": "cmake"})
        self.assertEqual([], parsed["build_args"])
        parsed = self._parse({"build_system": "cmake",
                              "build_args": ["--", "-k"]})
        self.assertEqual(["--", "-k"], parsed["build_args"])

    def test_configure_args_and_clean_paths_are_kept(self):
        self._tests_dir()
        parsed = self._parse({
            "build_system": "cmake",
            "configure_args": ["-DCMAKE_BUILD_TYPE=Debug"],
            "clean_paths": ["build/extra"],
        })
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Debug"], parsed["configure_args"])
        self.assertEqual([str(self.root / "build" / "extra")],
                         parsed["clean_paths"])

    def test_rejects_invalid_shapes(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test_project(
                {"test_project": []}, str(self.root), self._main_info())
        with self.assertRaises(ConfigError):
            test_config.parse_test_project(
                {"test_project": {"bad": 1}}, str(self.root),
                self._main_info())

    def test_rejects_missing_or_outside_source(self):
        with self.assertRaises(ConfigError):
            self._parse({"source_dir": "missing"})
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        with self.assertRaises(ConfigError):
            self._parse({"source_dir": outside})
        symlink = self.root / "tests-link"
        os.symlink(outside, str(symlink))
        with self.assertRaises(ConfigError):
            self._parse({"source_dir": "tests-link"})

    def test_rejects_invalid_build_system(self):
        self._tests_dir()
        for value in ("meson", "ninja", "auto "):
            with self.subTest(value=value):
                if value.strip() == "auto":
                    continue
                with self.assertRaises(ConfigError):
                    self._parse({"build_system": value})

    def test_rejects_build_args_with_jobs_flag(self):
        self._tests_dir()
        with self.assertRaises(ConfigError):
            self._parse({"build_args": ["-j4"]})

    def test_rejects_build_dir_outside_root_or_protected(self):
        self._tests_dir()
        for build_dir in ("../outside", ".", "tests", "build"):
            with self.subTest(build_dir=build_dir):
                with self.assertRaises(ConfigError):
                    self._parse({"build_dir": build_dir})

    def test_rejects_clean_paths_outside_root_or_root(self):
        self._tests_dir()
        for clean_path in ("../outside", "."):
            with self.subTest(clean_path=clean_path):
                with self.assertRaises(ConfigError):
                    self._parse({"clean_paths": [clean_path]})

    def test_rejects_project_file_outside_root(self):
        self._tests_dir()
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        (Path(outside) / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._parse({
                "build_system": "cmake",
                "project_file": str(Path(outside) / "CMakeLists.txt")})


if __name__ == "__main__":
    unittest.main()
