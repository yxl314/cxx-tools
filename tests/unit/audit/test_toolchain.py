# -*- coding: utf-8 -*-
"""``cxx_tools.audit.toolchain`` 的单元测试。"""

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common.errors import ConfigError
from cxx_tools.audit.toolchain import (make_executable, require_build_tools,
                                 require_run_env, require_target, require_tool)
from tests.support.audit.project import (load_config_text, prepare_project,
                                    write_text)

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
"""


def _config(root, extra=""):
    """准备最小工程并加载配置。"""
    prepare_project(root)
    return load_config_text(root, BASE + extra)


class TestToolchain(unittest.TestCase):
    """构建环境校验与 make 解析。"""

    def test_require_tool_absolute_executable_passes(self):
        require_tool(sys.executable, "python")

    def test_require_tool_missing_absolute_path_raises(self):
        with self.assertRaises(ConfigError):
            require_tool("/nonexistent/compiler-xyz", "compiler")

    def test_require_tool_empty_name_raises(self):
        with self.assertRaises(ConfigError):
            require_tool("", "compiler")

    def test_require_tool_missing_command_name_raises(self):
        with self.assertRaises(ConfigError):
            require_tool("no-such-build-tool-xyz", "build tool")

    def test_require_tool_uses_shared_absolute_path_helper(self):
        # Windows 3.13+ 的 rooted path 由 paths.is_absolute_path 统一判定；
        # 判定为绝对时只做文件可执行校验，不再走 PATH 查找。
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "compiler"
            tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            tool.chmod(0o755)
            with mock.patch(
                    "cxx_tools.common.preflight.is_absolute_path",
                    return_value=True), \
                 mock.patch("cxx_tools.common.preflight.find_tool",
                            side_effect=AssertionError("不应走 PATH 查找")):
                require_tool(str(tool), "compiler")

    def test_make_executable_default_posix_returns_make(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            cfg = _config(Path(tmp))
            self.assertEqual(make_executable(cfg), "make")

    def test_make_executable_windows_default_uses_platform_make(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True), mock.patch(
                "cxx_tools.common.host.default_make", return_value="mingw32-make"):
            cfg = _config(Path(tmp))
            self.assertEqual(make_executable(cfg), "mingw32-make")

    def test_make_executable_explicit_value_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True), mock.patch(
                "cxx_tools.common.host.default_make",
                side_effect=AssertionError("显式配置不应再探测默认值")):
            cfg = _config(Path(tmp))
            explicit = dataclasses.replace(
                cfg, tools=dataclasses.replace(cfg.tools, make="jom"))
            self.assertEqual(make_executable(explicit), "jom")

    def test_require_build_tools_cmake_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.find_tool", return_value=None):
            cfg = _config(Path(tmp))
            with self.assertRaises(ConfigError):
                require_build_tools(cfg)

    def test_require_build_tools_unsupported_system_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _config(Path(tmp))
            broken = dataclasses.replace(
                cfg, project=dataclasses.replace(cfg.project,
                                                build_system="meson"))
            with self.assertRaises(ConfigError):
                require_build_tools(broken)

    def test_require_build_tools_cmake_available_passes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.find_tool", return_value="/fake/cmake"):
            cfg = _config(Path(tmp))
            require_build_tools(cfg)

    def test_require_target_without_target_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _config(Path(tmp))
            empty = dataclasses.replace(
                cfg, project=dataclasses.replace(cfg.project, target=""))
            with self.assertRaises(ConfigError):
                require_target(empty, "asan", empty.asan)

    def test_require_run_env_with_available_tools_passes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.find_tool", return_value="/fake/tool"):
            cfg = _config(Path(tmp))
            require_run_env(cfg, "asan", cfg.asan)


    def test_require_target_with_targets_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _config(Path(tmp))
            spec = dataclasses.replace(cfg.asan, targets=["a"])
            require_target(cfg, "asan", spec)

    def test_require_build_tools_qmake_with_make_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(
                root, '[project]\nname = "demo"\nbuild_system = "qmake"\n')
            with mock.patch("cxx_tools.common.preflight.find_tool",
                            return_value="/fake/tool"):
                require_build_tools(cfg, need_make=True)

    def test_require_build_tools_qmake_without_make_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(
                root, '[project]\nname = "demo"\nbuild_system = "qmake"\n')
            with mock.patch("cxx_tools.common.preflight.find_tool",
                            return_value="/fake/tool"):
                require_build_tools(cfg, need_make=False)


if __name__ == "__main__":
    unittest.main()
