# -*- coding: utf-8 -*-
"""集成：预检与退出码流程（CLI 入口 + 假工具 PATH）。"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.cli import main
from tests.support.audit.fakes import fake_tool_env, write_fake_tool
from tests.support.audit.project import prepare_project, write_text

ALL_DISABLED = """
[project]
name = "demo"
root = "."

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
[ubsan]
enabled = false
"""

CPD_ONLY = """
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
[ubsan]
enabled = false

[cpd]
enabled = true
dirs = ["src"]
report = "reports/cpd.txt"
"""

MIXED = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
[ubsan]
enabled = false

[compat]
rules = ["enum_class"]
report = "reports/compat.txt"

[cpd]
enabled = true
dirs = ["src"]
report = "reports/cpd.txt"
"""

BUILD_DEBUG = """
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
enabled = true
"""


class TestPreflightFlow(unittest.TestCase):
    """预检裁剪、dry-run 与全跳过退出码。"""

    def test_cli_tidy_missing_clang_tidy_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(
                root / "audit.toml",
                '[project]\nname = "demo"\nroot = "."\n'
                'build_system = "cmake"\n[tidy]\nenabled = true\n'
                'compile_commands = "compile_commands.json"\n'
                '[compat]\nenabled = false\n[cpd]\nenabled = false\n'
                '[asan]\nenabled = false\n[valgrind]\nenabled = false\n')
            empty = root / "empty-bin"
            empty.mkdir()
            env, clear = fake_tool_env(empty)
            with mock.patch.dict(os.environ, env, clear=clear):
                self.assertEqual(main(["-c", str(path), "tidy"]), 2)

    def test_cli_tidy_mojibake_compile_db_returns_2(self):
        # #2：显式指定的坏数据库在预检阶段按配置错误退出 2，并给出可操作提示。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -Iæ¡\x8cé\x9d¢ -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json",
                       json.dumps(entry, ensure_ascii=False))
            path = write_text(
                root / "audit.toml",
                '[project]\nname = "demo"\nroot = "."\n'
                'build_system = "cmake"\n[tidy]\nenabled = true\n'
                'compile_commands = "compile_commands.json"\n'
                '[compat]\nenabled = false\n[cpd]\nenabled = false\n'
                '[asan]\nenabled = false\n[valgrind]\nenabled = false\n')
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(bin_dir, "clang-tidy", "exit 0\n")
            env, clear = fake_tool_env(bin_dir)
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stderr(stderr):
                code = main(["-c", str(path), "tidy"])
        self.assertEqual(code, 2)
        self.assertIn("编码损坏", stderr.getvalue())
        self.assertIn("非 ASCII", stderr.getvalue())

    def test_cli_clang_tidy_override_missing_lists_candidates(self):
        # --clang-tidy 覆盖为单元素候选；找不到时错误列出已试候选并退出 2。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            path = write_text(
                root / "audit.toml",
                '[project]\nname = "demo"\nroot = "."\n'
                'build_system = "cmake"\n[tidy]\nenabled = true\n'
                'compile_commands = "compile_commands.json"\n'
                '[compat]\nenabled = false\n[cpd]\nenabled = false\n'
                '[asan]\nenabled = false\n[valgrind]\nenabled = false\n')
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(bin_dir, "clang-tidy", "exit 0\n")
            env, clear = fake_tool_env(bin_dir)
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stderr(stderr):
                code = main(["-c", str(path), "--clang-tidy",
                             "clang-tidy-99", "tidy"])
        self.assertEqual(code, 2)
        self.assertIn("clang-tidy-99", stderr.getvalue())
        self.assertIn("checked candidates", stderr.getvalue())

    def test_cli_dry_run_build_debug_returns_0_with_fake_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(root / "audit.toml", BUILD_DEBUG)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(bin_dir, "cmake", "exit 0\n")
            write_fake_tool(bin_dir, "clang++", "exit 0\n")
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "--dry-run",
                             "build", "--kind", "debug"])
        self.assertEqual(code, 0)

    def test_cli_all_skipped_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(root / "audit.toml", CPD_ONLY)
            empty = root / "empty-bin"
            empty.mkdir()
            env, clear = fake_tool_env(empty)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "all"])
            summary = json.loads(
                (root / "reports" / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 2)
        self.assertTrue(summary["skipped_all"])

    def test_cli_no_enabled_checks_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(root / "audit.toml", ALL_DISABLED)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["-c", str(path), "all"]), 2)
                self.assertEqual(
                    main(["-c", str(path), "--check-config"]), 2)

    def test_cli_single_skipped_check_returns_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(root / "audit.toml", CPD_ONLY)
            empty = root / "empty-bin"
            empty.mkdir()
            env, clear = fake_tool_env(empty)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(main(["-c", str(path), "cpd"]), 0)

    def test_cli_mixed_skipped_and_passed_returns_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            path = write_text(root / "audit.toml", MIXED)
            empty = root / "empty-bin"
            empty.mkdir()
            env, clear = fake_tool_env(empty)
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "all"])
            summary = json.loads(
                (root / "reports" / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertTrue(summary["ok"])
        self.assertFalse(summary["skipped_all"])


if __name__ == "__main__":
    unittest.main()
