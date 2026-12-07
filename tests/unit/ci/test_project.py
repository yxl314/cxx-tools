# -*- coding: utf-8 -*-
"""ci/project 的单元测试。"""

from pathlib import Path
import os
import tempfile
import unittest


from cxx_tools.ci import project
from cxx_tools.common.errors import ConfigError


class TestProject(unittest.TestCase):
    """构建系统检测与 [build]/[tools]/[output] 解析。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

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

    def test_parse_tools_rejects_blank_tool_name(self):
        """CI-8：纯空白值按"空"报配置错误，而不是预检输出 not found:   。"""
        for value in ("   ", "\t\t", " \t "):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    project.parse_tools({"tools": {"cmake": value}})

    def test_parse_tools_strips_surrounding_whitespace(self):
        tools = project.parse_tools({"tools": {"cmake": "  cmake-custom  "}})
        self.assertEqual(tools["cmake"], "cmake-custom")

    def test_parse_tools_rejects_relative_path(self):
        """CI-1：执行 cwd 是构建目录，相对路径工具在加载期报配置错误。"""
        for value in ("toolbin/cmake", "./cmake", "../cmake"):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    project.parse_tools({"tools": {"cmake": value}})

    def test_parse_tools_accepts_absolute_path(self):
        path = os.path.join(os.sep, "opt", "tools", "cmake")
        tools = project.parse_tools({"tools": {"cmake": path}})
        self.assertEqual(tools["cmake"], path)

    def test_parse_tools_literal_make_maps_to_platform_default_on_windows(self):
        """R3C-4：显式 ``make`` 与缺省一样映射为平台 make，与 audit 统一。"""
        from unittest import mock
        literal = {"tools": {"make": "make"}}
        with mock.patch.object(project.host, "is_windows", return_value=True), \
                mock.patch.object(project.host, "default_make",
                                  return_value="mingw32-make"):
            self.assertEqual("mingw32-make",
                             project.parse_tools(literal)["make"])
        with mock.patch.object(project.host, "is_windows", return_value=False):
            self.assertEqual("make", project.parse_tools(literal)["make"])
        # 其它显式值仍原样使用（不误伤真正的工具名/绝对路径）。
        tools = project.parse_tools({"tools": {"make": "gmake"}})
        self.assertEqual("gmake", tools["make"])

    def test_parse_tools_probes_default_qmake_in_merged_env_path(self):
        """CI-1：Windows 默认 qmake 探测必须使用合并后的 PATH。"""
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost

        def fake_which(name, path=None):
            if name == "qmake" and path == "envbin":
                return os.path.join("envbin", "qmake")
            return None

        with FakeWindowsHost(project.host, True), \
                mock.patch.object(project, "which", side_effect=fake_which):
            tools = project.parse_tools({"tools": {}}, env={"PATH": "envbin"})
        self.assertEqual("qmake", tools["qmake"])

    def test_parse_tools_probes_default_make_in_merged_env_path(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost

        def fake_which(name, path=None):
            if name == "jom" and path == "envbin":
                return os.path.join("envbin", "jom.exe")
            return None

        with FakeWindowsHost(project.host, True), \
                mock.patch.object(project, "which", side_effect=fake_which):
            tools = project.parse_tools({"tools": {}}, env={"PATH": "envbin"})
        self.assertEqual("jom", tools["make"])

    def test_parse_tools_rejects_invalid_shapes(self):
        with self.assertRaises(ConfigError):
            project.parse_tools({"tools": ["cmake"]})
        with self.assertRaises(ConfigError):
            project.parse_tools({"tools": {"cmake": 1}})
        with self.assertRaises(ConfigError):
            project.parse_tools({"tools": {"cmake": ""}})

    def test_parse_tools_keeps_explicit_windows_qmake_name(self):
        from tests.support.ci.fakes import FakeWindowsHost
        with FakeWindowsHost(project.host, True):
            tools = project.parse_tools({"tools": {"qmake": "qmake5"}})
        self.assertEqual(tools["qmake"], "qmake5")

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

    def test_parse_output_blank_dir_uses_default(self):
        output = project.parse_output({"output": {"dir": "  "}}, str(self.root))
        self.assertEqual(output["dir"], str(self.root / "ci-logs"))

    def test_parse_tools_accepts_explicit_non_qmake_tool(self):
        tools = project.parse_tools({"tools": {"cmake": "cmake-custom",
                                               "make": "make-custom"}})
        self.assertEqual(tools["cmake"], "cmake-custom")
        self.assertEqual(tools["make"], "make-custom")

    def test_parse_tools_accepts_explicit_qmake_on_posix(self):
        from tests.support.ci.fakes import FakeWindowsHost
        with FakeWindowsHost(project.host, False):
            tools = project.parse_tools({"tools": {"qmake": "qmake5"}})
        self.assertEqual(tools["qmake"], "qmake5")


    def test_parse_tools_probes_posix_qmake_candidates(self):
        """CI2-7：POSIX 系统 Qt6 只提供 qmake6 时默认探测到它。"""
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost

        def fake_which(name, path=None):
            return "/usr/bin/qmake6" if name == "qmake6" else None

        with FakeWindowsHost(project.host, False), \
                mock.patch.object(project, "which", side_effect=fake_which):
            tools = project.parse_tools({"tools": {}},
                                        env={"PATH": "/usr/bin"})
        self.assertEqual("qmake6", tools["qmake"])

    def test_parse_tools_posix_defaults_to_first_candidate_when_none_found(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost
        with FakeWindowsHost(project.host, False), \
                mock.patch.object(project, "which", return_value=None):
            tools = project.parse_tools({"tools": {}},
                                        env={"PATH": "/usr/bin"})
        self.assertEqual("qmake", tools["qmake"])
        self.assertEqual("make", tools["make"])

    def test_parse_tools_posix_make_accepts_gmake_fallback(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost

        def fake_which(name, path=None):
            return "/usr/bin/gmake" if name == "gmake" else None

        with FakeWindowsHost(project.host, False), \
                mock.patch.object(project, "which", side_effect=fake_which):
            tools = project.parse_tools({"tools": {}},
                                        env={"PATH": "/usr/bin"})
        self.assertEqual("gmake", tools["make"])


if __name__ == "__main__":
    unittest.main()
