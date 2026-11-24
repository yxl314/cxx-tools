# -*- coding: utf-8 -*-
"""ci/test_config 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest


from cxx_tools.ci import test_config
from cxx_tools.common.errors import ConfigError


class TestTestConfig(unittest.TestCase):
    """[test] 与 [test_project] 的公开解析行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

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

    def test_parse_test_project_outside_root_is_rejected(self):
        main = {"build_system": "cmake", "build": str(self.root / "build"),
                "build_real": str(self.root / "build"),
                "source_real": str(self.root), "build_args": []}
        with self.assertRaises(ConfigError):
            test_config.parse_test_project(
                {"test_project": {"source_dir": "../elsewhere"}},
                str(self.root), main)

    def _main_info(self, build_system="cmake", build_args=None):
        return {"build_system": build_system,
                "build": str(self.root / "build"),
                "build_real": str(self.root / "build"),
                "source_real": str(self.root),
                "build_args": list(build_args or [])}

    def test_parse_test_project_rejects_invalid_shapes(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test_project({"test_project": []},
                                           str(self.root), self._main_info())
        with self.assertRaises(ConfigError):
            test_config.parse_test_project({"test_project": {"bad": 1}},
                                           str(self.root), self._main_info())

    def test_parse_test_project_rejects_missing_or_outside_source(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test_project(
                {"test_project": {"source_dir": "missing"}},
                str(self.root), self._main_info())
        import shutil
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        with self.assertRaises(ConfigError):
            test_config.parse_test_project(
                {"test_project": {"source_dir": outside}},
                str(self.root), self._main_info())

    def test_parse_test_project_rejects_invalid_build_system(self):
        (self.root / "tests").mkdir()
        with self.assertRaises(ConfigError):
            test_config.parse_test_project(
                {"test_project": {"source_dir": "tests",
                                  "build_system": "meson"}},
                str(self.root), self._main_info())

    def test_parse_test_project_rejects_jobs_flag_in_build_args(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            test_config.parse_test_project(
                {"test_project": {"source_dir": "tests",
                                  "build_args": ["-j4"]}},
                str(self.root), self._main_info())

    def test_parse_test_project_blank_paths_use_defaults(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        parsed = test_config.parse_test_project(
            {"test_project": {"source_dir": "  ", "build_dir": ""}},
            str(self.root), self._main_info())
        self.assertEqual(parsed["source"], str(self.root / "tests"))
        self.assertEqual(parsed["build"], str(self.root / "build-tests"))

    def test_parse_test_project_inherits_build_args_for_same_system(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        parsed = test_config.parse_test_project(
            {"test_project": {"source_dir": "tests"}},
            str(self.root), self._main_info("cmake", ["-j2"]))
        self.assertEqual(parsed["build_args"], ["-j2"])
        self.assertEqual(parsed["clean_raw"][0], parsed["build"])

    def test_parse_test_project_drops_build_args_for_other_system(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "app.pro").write_text(
            "SOURCES += a.cpp\n", encoding="utf-8")
        parsed = test_config.parse_test_project(
            {"test_project": {"source_dir": "tests",
                              "build_system": "qmake",
                              "configure_args": ["-config", "release"],
                              "clean_paths": ["extra"],
                              "project_file": "tests/app.pro"}},
            str(self.root), self._main_info("cmake", ["-j2"]))
        self.assertEqual(parsed["build_args"], [])
        self.assertEqual(parsed["configure_args"], ["-config", "release"])
        self.assertIn("extra", parsed["clean_raw"])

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

    def test_parse_test_rejects_empty_executable(self):
        with self.assertRaises(ConfigError):
            test_config.parse_test(
                {"test": {"framework": "gtest", "executables": [""]}},
                str(self.root), "build")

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
        test_project = {"build": str(self.root / "build-tests")}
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
                test_config, "FRAMEWORKS",
                ("none", "ctest", "gtest", "qtest", "custom", "future")):
            parsed = test_config.parse_test(
                {"test": {"framework": "future"}},
                str(self.root), "build")
        self.assertEqual(parsed["framework"], "future")


if __name__ == "__main__":
    unittest.main()
