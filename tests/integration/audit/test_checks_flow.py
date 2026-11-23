# -*- coding: utf-8 -*-
"""集成：检查项执行流程（clang-tidy / PMD CPD / compat）。"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.cli import main
from tests.support.audit.fakes import fake_tool_env, write_fake_tool
from tests.support.audit.project import load_config_text, prepare_project, write_text

DISABLED = ("[tidy]\nenabled = false\n[cpd]\nenabled = false\n"
            "[asan]\nenabled = false\n[valgrind]\nenabled = false\n")

TIDY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = true
compile_commands = "compile_commands.json"
fail_on_warnings = {fail_on_warnings}

[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
"""

CPD = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
enabled = false
[compat]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false

[cpd]
enabled = true
dirs = ["src"]
report = "reports/cpd.txt"
"""

ALL_PASS = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[compat]
rules = ["enum_class"]
report = "reports/compat.txt"

[tidy]
enabled = false
[cpd]
enabled = true
dirs = ["src"]
report = "reports/cpd.txt"
[asan]
enabled = false
[valgrind]
enabled = false
[ubsan]
enabled = false
"""

COMPAT = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[compat]
rules = ["enum_class"]
report = "reports/compat.txt"

[tidy]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
"""


def _write_pmd_tools(bin_dir, body):
    """写假 pmd；Windows 上 pmd.bat 启动器还要求 PATH 里有 java。"""
    write_fake_tool(bin_dir, "pmd", body)
    if os.name == "nt":
        write_fake_tool(bin_dir, "java", "exit 0\n")


def _tidy_project(root, fail_on_warnings=True, extra_source=None):
    """准备 tidy 集成工程。"""
    prepare_project(root)
    if extra_source:
        write_text(root / "src" / extra_source, "int other;\n")
    entry = [{
        "directory": str(root),
        "file": str(root / "src" / "a.cpp"),
        "command": "c++ -c src/a.cpp",
    }]
    write_text(root / "compile_commands.json", json.dumps(entry))
    return write_text(
        root / "audit.toml",
        TIDY.format(fail_on_warnings=str(fail_on_warnings).lower()))


class TestChecksFlow(unittest.TestCase):
    """检查项经 CLI 入口的完整数据流。"""

    def test_cli_tidy_warning_returns_1_and_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=True)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(
                bin_dir, "clang-tidy",
                'echo "src/a.cpp:1:1: warning: fake [check]"\nexit 0\n',
                'echo "src/a.cpp:1:1: warning: fake [check]"\r\nexit 0')
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "tidy"])
            self.assertEqual(code, 1)
            self.assertTrue((root / "reports" / "clang-tidy.txt").is_file())

    def test_cli_tidy_skips_files_outside_compile_db(self):
        # 传给 clang-tidy 的 argv 是外部工具调用契约：只应包含编译库里的 TU。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=False,
                                 extra_source="b.cpp")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "tidy-calls.txt"
            write_fake_tool(
                bin_dir, "clang-tidy",
                'echo "$@" >> "{0}"\nexit 0\n'.format(calls),
                '@echo %* >> "{0}"\r\nexit 0'.format(calls))
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "tidy"])
            invoked = calls.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("a.cpp", invoked)
        self.assertNotIn("b.cpp", invoked)

    def test_cli_tidy_generates_config_without_project_tidy_file(self):
        # 项目根没有 .clang-tidy；argv 里的 --config 应来自 cxx_tools.audit 组开关。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=False)
            write_text(
                root / "audit.toml",
                '[project]\nname = "demo"\nroot = "."\n'
                'build_system = "cmake"\ntarget = "demo"\n'
                '[tidy]\nenabled = true\n'
                'compile_commands = "compile_commands.json"\n'
                'fail_on_warnings = false\n'
                '[tidy.groups]\nnull_pointer = true\n'
                '[compat]\nenabled = false\n[cpd]\nenabled = false\n'
                '[asan]\nenabled = false\n[valgrind]\nenabled = false\n')
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "tidy-calls.txt"
            write_fake_tool(
                bin_dir, "clang-tidy",
                'echo "$@" >> "{0}"\nexit 0\n'.format(calls),
                '@echo %* >> "{0}"\r\nexit 0'.format(calls))
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "tidy"])
            invoked = calls.read_text(encoding="utf-8")
            self.assertFalse((root / ".clang-tidy").exists())
        self.assertEqual(code, 0)
        self.assertIn("--config=", invoked)
        self.assertIn("clang-analyzer-core.NullDereference", invoked)
        self.assertIn("SystemHeaders", invoked)

    def test_cli_tidy_uses_first_available_candidate(self):
        # #[tidy].clang_tidy 数组按序探测：clang-tidy-17 不存在时用 clang-tidy。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=False)
            text = path.read_text(encoding="utf-8").replace(
                "[tidy]\nenabled = true\n",
                "[tidy]\nenabled = true\n"
                'clang_tidy = ["clang-tidy-17", "clang-tidy"]\n')
            path.write_text(text, encoding="utf-8")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "tidy-calls.txt"
            write_fake_tool(
                bin_dir, "clang-tidy",
                'echo "$@" >> "{0}"\nexit 0\n'.format(calls),
                '@echo %* >> "{0}"\r\nexit 0'.format(calls))
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "tidy"])
            invoked = calls.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("--config=", invoked)

    def test_cli_cpd_duplicate_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(root / "audit.toml", CPD)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _write_pmd_tools(
                bin_dir,
                'echo "Found a 5 line (20 tokens) duplication"\nexit 0\n')
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "cpd"])
            self.assertEqual(code, 1)

    def test_cli_compat_violation_returns_1_and_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "src" / "a.cpp",
                       "enum class Color { Red };\n")
            path = write_text(root / "audit.toml", COMPAT)
            with redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "compat"])
            self.assertEqual(code, 1)
            self.assertTrue((root / "reports" / "compat.txt").is_file())

    def test_cli_all_with_passing_checks_returns_0_and_writes_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(root / "audit.toml", ALL_PASS)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _write_pmd_tools(bin_dir,
                             'echo "No duplicates found"\nexit 0\n')
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "all"])
            summary = json.loads(
                (root / "reports" / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertTrue(summary["ok"])
        cpd_entry = next(item for item in summary["checks"]
                         if item["name"] == "cpd")
        self.assertFalse(cpd_entry["skipped"])

    def test_cli_tidy_mingw_database_is_prepared_on_windows(self):
        # MinGW 兼容数据库（文件系统可观察）与 --extra-arg（clang-tidy 调用契约）。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            source = root / "src" / "a.cpp"
            entry = [{
                "directory": str(root),
                "file": str(source),
                "arguments": ["g++", "-c", "-mthreads", "-Wa,-mbig-obj",
                              "-std=gnu++17", str(source)],
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            path = write_text(
                root / "audit.toml",
                TIDY.format(fail_on_warnings="false"))
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "tidy-calls.txt"
            write_fake_tool(
                bin_dir, "clang-tidy",
                'echo "$@" >> "{0}"\nexit 0\n'.format(calls),
                '@echo %* >> "{0}"\r\nexit 0'.format(calls))
            env, clear = fake_tool_env(bin_dir)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "tidy"])
            prepared = (root / "clang-tidy-db"
                        / "compile_commands.json").read_text(encoding="utf-8")
            invoked = calls.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("--extra-arg=--target=x86_64-w64-windows-gnu", invoked)
        self.assertNotIn("-mthreads", prepared)




if __name__ == "__main__":
    unittest.main()
