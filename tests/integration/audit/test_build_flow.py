# -*- coding: utf-8 -*-
"""集成：构建流程（cmake/qmake 构建与编译数据库生成）。"""

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.build import Builder
from cxx_tools.audit.cli import main
from tests.support.audit.fakes import fake_tool_env, write_fake_tool
from tests.support.audit.project import load_config_text, prepare_project, write_text

QMAKE = """
[project]
name = "qmake-demo"
root = "."
build_system = "qmake"
project_file = "demo.pro"
build_dir = "build/audit"
target = "demo_app"
qmake = "qmake"

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false

[valgrind]
build_dir = "build/debug"
"""

CMAKE = """
[project]
name = "cmake-demo"
root = "."
build_system = "cmake"
build_dir = "build/audit"
target = "demo"

[asan]
enabled = true
build_dir = "build/asan"
output = "artifacts/asan-demo"

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[valgrind]
enabled = false
"""


UBSAN = """
[project]
name = "cmake-demo"
root = "."
build_system = "cmake"
build_dir = "build/audit"
target = "demo"

[ubsan]
enabled = true
build_dir = "build/ubsan"
output = "artifacts/ubsan-demo"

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


class TestBuildFlow(unittest.TestCase):
    """构建命令与产物路径的复合流程。"""

    @unittest.skipIf(__import__("os").name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现，Windows 用 probes 覆盖")
    def test_build_debug_qmake_uses_target_variable(self):
        # qmake 的 TARGET= 参数是 qmake 的对外调用契约（决定产物名）。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "qmake-calls.txt"
            write_fake_tool(
                bin_dir, "qmake",
                'echo "$@" >> "{0}"\nexit 0\n'.format(calls),
                '@echo %* >> "{0}"\r\nexit 0'.format(calls))
            write_fake_tool(
                bin_dir, "make",
                'printf "#!/bin/sh\\n" > demo_app\n/bin/chmod +x demo_app\n'
                'exit 0\n',
                'echo demo > demo_app.exe\r\nexit 0')
            cfg = load_config_text(root, QMAKE)
            env, clear = fake_tool_env(bin_dir)
            import os
            from unittest import mock
            with mock.patch.dict(os.environ, env, clear=clear):
                found = Builder(cfg).build_debug()
            self.assertEqual(found.name, "demo_app")
            self.assertIn("TARGET=demo_app",
                          calls.read_text(encoding="utf-8"))

    @unittest.skipIf(__import__("os").name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现，Windows 用 probes 覆盖")
    def test_build_asan_cmake_copies_output_to_configured_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(
                bin_dir, "cmake",
                'build_dir=""\nprev=""\nfor arg in "$@"; do\n'
                '  if [ "$1" = "--build" ]; then build_dir="$2"; fi\n'
                '  if [ "$prev" = "-B" ]; then build_dir="$arg"; fi\n'
                '  prev="$arg"\ndone\n'
                '[ -n "$build_dir" ] && mkdir -p "$build_dir"\n'
                'printf "#!/bin/sh\\n" > "$build_dir/demo"\n'
                '/bin/chmod +x "$build_dir/demo"\nexit 0\n')
            cfg = load_config_text(root, CMAKE)
            env, clear = fake_tool_env(bin_dir)
            import os
            from unittest import mock
            with mock.patch.dict(os.environ, env, clear=clear):
                output = Builder(cfg).build_asan()
            self.assertEqual(output, root / "artifacts/asan-demo")
            self.assertTrue(output.is_file())
            self.assertTrue(output.stat().st_mode & 0o111)

    @unittest.skipIf(__import__("os").name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现，Windows 用 probes 覆盖")
    def test_build_ubsan_cmake_copies_output_to_configured_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(
                bin_dir, "cmake",
                'build_dir=""\nprev=""\nfor arg in "$@"; do\n'
                '  if [ "$1" = "--build" ]; then build_dir="$2"; fi\n'
                '  if [ "$prev" = "-B" ]; then build_dir="$arg"; fi\n'
                '  prev="$arg"\ndone\n'
                '[ -n "$build_dir" ] && mkdir -p "$build_dir"\n'
                'printf "#!/bin/sh\\n" > "$build_dir/demo"\n'
                '/bin/chmod +x "$build_dir/demo"\nexit 0\n')
            cfg = load_config_text(root, UBSAN)
            env, clear = fake_tool_env(bin_dir)
            import os
            from unittest import mock
            with mock.patch.dict(os.environ, env, clear=clear):
                output = Builder(cfg).build_ubsan()
            self.assertEqual(output, root / "artifacts/ubsan-demo")
            self.assertTrue(output.is_file())
            self.assertTrue(output.stat().st_mode & 0o111)

    @unittest.skipIf(__import__("os").name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现，Windows 用 probes 覆盖")
    def test_compile_commands_qmake_falls_back_to_compiledb_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(bin_dir, "qmake", "exit 0\n")
            write_fake_tool(
                bin_dir, "make",
                'if [ "$1" = "-n" ]; then echo "g++ -c src/a.cpp"; fi\n'
                'exit 0\n')
            write_fake_tool(
                bin_dir, "compiledb",
                'if [ "$1" = "-n" ]; then exit 2; fi\n'
                'printf "[]" > compile_commands.json\nexit 0\n')
            cfg = load_config_text(root, QMAKE)
            env, clear = fake_tool_env(bin_dir)
            import os
            from unittest import mock
            with mock.patch.dict(os.environ, env, clear=clear):
                path = Builder(cfg).ensure_compile_commands()
            self.assertEqual(path, root / "build/audit/compile_commands.json")
            self.assertTrue(path.is_file())

    def test_cli_build_asan_with_project_root_dir_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            cfg = CMAKE.replace('build_dir = "build/asan"',
                                'build_dir = "."')
            path = write_text(root / "audit.toml", cfg)
            self.assertEqual(
                main(["-c", str(path), "build", "--kind", "asan"]), 2)


if __name__ == "__main__":
    unittest.main()
