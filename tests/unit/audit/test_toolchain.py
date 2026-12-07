# -*- coding: utf-8 -*-
"""``cxx_tools.audit.toolchain`` 的单元测试。"""

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


from cxx_tools.common.errors import ConfigError
from cxx_tools.common.preflight import require_tool
from cxx_tools.audit.toolchain import (require_build_tools,
                                 require_build_env, require_target)
from tests.support.audit.project import (load_config_text, prepare_project,
                                    write_text)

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
[debug]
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
                 mock.patch("cxx_tools.common.preflight.which",
                            side_effect=AssertionError("不应走 PATH 查找")):
                require_tool(str(tool), "compiler")

    def test_require_build_tools_cmake_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value=None):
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
                "cxx_tools.common.preflight.which", return_value="/fake/cmake"):
            cfg = _config(Path(tmp))
            require_build_tools(cfg)

    def test_require_target_without_target_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _config(Path(tmp))
            empty = dataclasses.replace(
                cfg, project=dataclasses.replace(cfg.project, target=""))
            with self.assertRaises(ConfigError):
                require_target(empty, "asan")

    def test_require_build_env_with_available_tools_passes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value="/fake/tool"):
            cfg = _config(Path(tmp))
            require_build_env(cfg, "asan")

    def test_require_build_tools_qmake_with_make_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(
                root, '[project]\nname = "demo"\nbuild_system = "qmake"\n')
            with mock.patch("cxx_tools.common.preflight.which",
                            return_value="/fake/tool"):
                require_build_tools(cfg, need_make=True)

    def test_require_build_tools_qmake_without_make_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(
                root, '[project]\nname = "demo"\nbuild_system = "qmake"\n')
            with mock.patch("cxx_tools.common.preflight.which",
                            return_value="/fake/tool"):
                require_build_tools(cfg, need_make=False)


class TestBuildFlagCompatibility(unittest.TestCase):
    """gcc 系编译器 + clang 专属 sanitizer 参数的预检（bug-hunt NA-2）。"""

    GCC_DEFAULT = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[debug]

[asan]
compiler = "g++"
"""

    GCC_CLANG_ONLY = GCC_DEFAULT.replace(
        'compiler = "g++"',
        'compiler = "g++"\n'
        'cxxflags = ["-fsanitize=address", '
        '"-fsanitize-address-use-after-return=always"]')

    CLANG_DEFAULT = GCC_DEFAULT.replace('compiler = "g++"',
                                        'compiler = "clang++"')

    def _config(self, root, body):
        """准备最小工程并加载给定配置。"""
        prepare_project(root)
        return load_config_text(root, body)

    def test_gcc_asan_default_flags_pass_preflight(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value="/fake/tool"):
            cfg = self._config(Path(tmp), self.GCC_DEFAULT)
            require_build_env(cfg, "asan")

    def test_gcc_asan_explicit_clang_only_flag_raises(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value="/fake/tool"):
            cfg = self._config(Path(tmp), self.GCC_CLANG_ONLY)
            with self.assertRaises(ConfigError) as raised:
                require_build_env(cfg, "asan")
        message = str(raised.exception)
        self.assertIn("-fsanitize-address-use-after-return=always", message)
        self.assertIn("g++", message)

    def test_clang_asan_explicit_clang_only_flag_passes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value="/fake/tool"):
            cfg = self._config(
                Path(tmp),
                self.CLANG_DEFAULT.replace(
                    'compiler = "clang++"',
                    'compiler = "clang++"\n'
                    'cxxflags = ["-fsanitize=address", '
                    '"-fsanitize-address-use-after-return=always"]'))
            require_build_env(cfg, "asan")

    UBSAN_GCC_EXT = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[asan]
[debug]

[ubsan]
compiler = "g++"
checks = ["undefined", "integer"]
"""

    def test_gcc_ubsan_clang_extension_check_raises(self):
        # g++ 只支持 -fsanitize=undefined，扩展组必然在 cmake 阶段失败：
        # 预检要提前报配置错误（与运行期一致）。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value="/fake/tool"):
            cfg = self._config(Path(tmp), self.UBSAN_GCC_EXT)
            with self.assertRaises(ConfigError) as raised:
                require_build_env(cfg, "ubsan")
        message = str(raised.exception)
        self.assertIn("integer", message)
        self.assertIn("undefined", message)

    def test_clang_ubsan_clang_extension_check_passes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value="/fake/tool"):
            cfg = self._config(
                Path(tmp),
                self.UBSAN_GCC_EXT.replace('compiler = "g++"',
                                           'compiler = "clang++"'))
            require_build_env(cfg, "ubsan")

    def test_debug_section_has_no_ldflags_and_still_passes(self):
        # DebugConfig 没有 ldflags；共用校验不能因此 AttributeError。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.preflight.which", return_value="/fake/tool"):
            cfg = self._config(Path(tmp), self.GCC_DEFAULT)
            require_build_env(cfg, "debug")


if __name__ == "__main__":
    unittest.main()
