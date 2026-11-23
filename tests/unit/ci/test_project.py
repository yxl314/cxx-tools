# -*- coding: utf-8 -*-
"""ci_tool/project 的单元测试。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci import project
from cxx_tools.common.errors import ConfigError


class TestProject(unittest.TestCase):
    """构建系统检测与 [build]/[tools]/[output] 解析。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_detect_build_system_cmake_and_qmake(self):
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        self.assertEqual(project.detect_build_system(str(self.root)), "cmake")
        (self.root / "CMakeLists.txt").unlink()
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        self.assertEqual(project.detect_build_system(str(self.root)), "qmake")

    def test_detect_build_system_without_entry_raises(self):
        with self.assertRaises(ConfigError):
            project.detect_build_system(str(self.root))

    def test_checked_build_dir_rejects_escape_from_root(self):
        root_real = os.path.realpath(str(self.root))
        with self.assertRaises(ConfigError):
            project.checked_build_dir("../outside", str(self.root), root_real,
                                      "build_dir", [(root_real, "project_root")])

    def test_parse_build_script_mode_requires_executable_script(self):
        script = self.root / "build.sh"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(str(script), 0o755)
        parsed = project.parse_build(
            {"build": {"mode": "script", "script": "build.sh"}}, str(self.root))
        self.assertEqual(parsed["mode"], "script")
        self.assertEqual(parsed["script"], str(script))

    def test_parse_build_rejects_script_and_command_together(self):
        with self.assertRaises(ConfigError):
            project.parse_build({"build": {"mode": "script",
                                           "script": "a.sh",
                                           "command": ["sh"]}}, str(self.root))

    def test_parse_output_defaults_to_log_dir_under_root(self):
        output = project.parse_output({}, str(self.root))
        self.assertEqual(output["build"], "all")
        self.assertEqual(output["dir"], str(self.root / "ci-logs"))

    def test_parse_tools_rejects_empty_tool_name(self):
        with self.assertRaises(ConfigError):
            project.parse_tools({"tools": {"cmake": ""}})

    def test_detect_build_system_rejects_both_entries(self):
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        with self.assertRaises(ConfigError):
            project.detect_build_system(str(self.root))

    def test_checked_build_dir_rejects_existing_file(self):
        target = self.root / "build-file"
        target.write_text("x\n", encoding="utf-8")
        root_real = os.path.realpath(str(self.root))
        with self.assertRaises(ConfigError):
            project.checked_build_dir("build-file", str(self.root), root_real,
                                      "build_dir", [(root_real, "project_root")])

    def test_parse_tools_rejects_invalid_shapes(self):
        with self.assertRaises(ConfigError):
            project.parse_tools({"tools": ["cmake"]})
        with self.assertRaises(ConfigError):
            project.parse_tools({"tools": {"cmake": 1}})
        with self.assertRaises(ConfigError):
            project.parse_tools({"tools": {"cmake": ""}})

    def test_parse_tools_maps_windows_qmake_alias(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWhich, FakeWindowsHost
        with FakeWindowsHost(project.host, True), mock.patch(
                "shutil.which", side_effect=FakeWhich("qmake-qt5")):
            tools = project.parse_tools({"tools": {"qmake": "qmake5"}})
        self.assertEqual(tools["qmake"], "qmake-qt5")

    def test_parse_build_rejects_invalid_configurations(self):
        cases = [
            {"build": ["auto"]},
            {"build": {"unknown": 1}},
            {"build": {"mode": "bogus"}},
            {"build": {"mode": "auto", "script": "a.sh"}},
            {"build": {"mode": "script", "script": "a.sh",
                       "command": ["sh"]}},
            {"build": {"mode": "script"}},
            {"build": {"mode": "script", "script": ""}},
            {"build": {"mode": "script", "script": "missing.sh"}},
            {"build": {"mode": "command", "script": "a.sh",
                       "command": ["sh"]}},
            {"build": {"mode": "command"}},
        ]
        for case in cases:
            with self.assertRaises(ConfigError):
                project.parse_build(case, str(self.root))

    def test_parse_build_rejects_non_executable_script(self):
        from unittest import mock
        script = self.root / "build.sh"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        with mock.patch.object(project.host, "is_executable",
                               return_value=False):
            with self.assertRaises(ConfigError):
                project.parse_build({"build": {"mode": "script",
                                               "script": "build.sh"}},
                                    str(self.root))

    def test_parse_output_rejects_invalid_configurations(self):
        with self.assertRaises(ConfigError):
            project.parse_output({"output": []}, str(self.root))
        with self.assertRaises(ConfigError):
            project.parse_output({"output": {"build": "bogus"}}, str(self.root))
        with self.assertRaises(ConfigError):
            project.parse_output({"output": {"test": "bogus"}}, str(self.root))
        with self.assertRaises(ConfigError):
            project.parse_output({"output": {"dir": ""}}, str(self.root))

    def test_resolve_project_file_validates_explicit_value(self):
        with self.assertRaises(ConfigError):
            project.resolve_project_file({"project_file": ""}, str(self.root),
                                         str(self.root), "cmake", "config")
        with self.assertRaises(ConfigError):
            project.resolve_project_file({"project_file": "nope"},
                                         str(self.root), str(self.root),
                                         "cmake", "config")

    def test_resolve_project_file_requires_cmake_entry(self):
        with self.assertRaises(ConfigError):
            project.resolve_project_file({}, str(self.root), str(self.root),
                                         "cmake", "config")

    def test_resolve_project_file_requires_single_qmake_entry(self):
        with self.assertRaises(ConfigError):
            project.resolve_project_file({}, str(self.root), str(self.root),
                                         "qmake", "config")
        (self.root / "a.pro").write_text("SOURCES += a.cpp\n", encoding="utf-8")
        (self.root / "b.pro").write_text("SOURCES += b.cpp\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            project.resolve_project_file({}, str(self.root), str(self.root),
                                         "qmake", "config")

    def test_parse_tools_accepts_explicit_non_qmake_tool(self):
        tools = project.parse_tools({"tools": {"cmake": "cmake-custom",
                                               "make": "make-custom"}})
        self.assertEqual(tools["cmake"], "cmake-custom")
        self.assertEqual(tools["make"], "make-custom")

    def test_parse_tools_accepts_explicit_qmake_on_posix(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost
        with FakeWindowsHost(project.host, False):
            tools = project.parse_tools({"tools": {"qmake": "qmake5"}})
        self.assertEqual(tools["qmake"], "qmake5")


if __name__ == "__main__":
    unittest.main()
