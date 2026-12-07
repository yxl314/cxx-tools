# -*- coding: utf-8 -*-
"""集成：asan 默认参数与编译器家族的一致性（bug-hunt NA-2）。

``[asan] compiler="g++"`` 时默认 cxxflags 必须是 gcc 能接受通用参数；
``--check-config`` 的结论与真实构建必须一致，显式配置的 clang 专属参数要在
预检阶段报配置错误而不是等 cmake 吐 unrecognized command line option。
"""

import os
import unittest
from pathlib import Path

from cxx_tools.audit.cli import main
from tests.support.audit.cli_flow import run_cli
from tests.support.audit.fakes import write_fake_tool
from tests.support.audit.project import temp_project, write_text

ASAN = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[ubsan]
[debug]

[asan]
compiler = "g++"
{cxxflags}
"""

CLANG_ONLY = 'cxxflags = ["-fsanitize=address", ' \
             '"-fsanitize-address-use-after-return=always", ' \
             '"-fno-omit-frame-pointer", "-g"]'

FAKE_CMAKE = (
    'echo "$@" >> "{calls}"\n'
    'build_dir=""\n'
    'prev=""\n'
    'for arg in "$@"; do\n'
    '  if [ "$1" = "--build" ]; then build_dir="$2"; fi\n'
    '  if [ "$prev" = "-B" ]; then build_dir="$arg"; fi\n'
    '  prev="$arg"\ndone\n'
    '[ -n "$build_dir" ] && printf "#!/bin/sh\\n" > "$build_dir/demo"\n'
    '[ -n "$build_dir" ] && /bin/chmod +x "$build_dir/demo"\n'
    'exit 0\n')


def _write_bin(root):
    """写假 cmake/g++ 并返回 (bin 目录, cmake 参数记录文件)。"""
    bin_dir = root / "bin"
    bin_dir.mkdir()
    calls = root / "cmake-calls.txt"
    write_fake_tool(bin_dir, "cmake", FAKE_CMAKE.format(calls=calls))
    write_fake_tool(bin_dir, "g++", "exit 0\n")
    write_fake_tool(bin_dir, "clang++", "exit 0\n")
    return bin_dir, calls


def _configure_flags(calls):
    """从 cmake 调用记录里取配置阶段的 CMAKE_CXX_FLAGS。"""
    for line in calls.read_text(encoding="utf-8").splitlines():
        if not line.startswith("-S "):
            continue
        for item in line.split():
            if item.startswith("-DCMAKE_CXX_FLAGS="):
                return item
    raise AssertionError("没有记录到 cmake 配置调用：{0}".format(calls))


class TestAsanCompilerConsistency(unittest.TestCase):
    """g++ 的 asan 默认参数：预检通过且真实参数不含 clang 专属项。"""

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_check_config_gcc_asan_default_passes(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", ASAN.format(cxxflags=""))
            bin_dir, _calls = _write_bin(root)
            code = run_cli(["-c", str(path), "--check-config", "asan"],
                           bin_dir)
        self.assertEqual(code, 0)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_run_gcc_asan_builds_without_clang_only_flag(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", ASAN.format(cxxflags=""))
            bin_dir, calls = _write_bin(root)
            code = run_cli(["-c", str(path), "asan"], bin_dir)
            flags = _configure_flags(calls)
        self.assertEqual(code, 0)
        self.assertNotIn("use-after-return", flags)
        self.assertIn("-fsanitize=address", flags)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 上 asan 整体 SKIPPED")
    def test_check_config_rejects_explicit_clang_only_flag_on_gcc(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml",
                              ASAN.format(cxxflags=CLANG_ONLY))
            code = main(["-c", str(path), "--check-config", "asan"])
        self.assertEqual(code, 2)


UBSAN = """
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
{checks}
"""


class TestUbsanCheckConsistency(unittest.TestCase):
    """g++ + clang 扩展 ubsan 检查组：check-config 与运行期一致（NA-2 同源）。"""

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_check_config_gcc_ubsan_default_passes(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", UBSAN.format(checks=""))
            bin_dir, _calls = _write_bin(root)
            code = run_cli(["-c", str(path), "--check-config", "ubsan"],
                           bin_dir)
        self.assertEqual(code, 0)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 上 ubsan 整体 SKIPPED")
    def test_check_config_rejects_gcc_ubsan_extension_group(self):
        with temp_project() as root:
            path = write_text(
                root / "audit.toml",
                UBSAN.format(checks='checks = ["undefined", "integer"]'))
            code = main(["-c", str(path), "--check-config", "ubsan"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
