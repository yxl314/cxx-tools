# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.cpd`` 的单元测试（run_command/which 全部用替身）。"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.audit.checks.cpd import run_cpd
from cxx_tools.common.process import CommandResult
from tests.support.audit.project import load_config_text, prepare_project, write_text
from tests.support.audit.project import temp_project

BASE = """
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

class TestCpd(unittest.TestCase):
    """CPD 结果判定与缺件降级。"""

    def test_run_cpd_missing_pmd_returns_skipped(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which", return_value=None):
                result = run_cpd(cfg)
        self.assertTrue(result.skipped)
        self.assertFalse(result.ok)

    def test_run_cpd_duplicate_output_returns_failure(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            result_command = CommandResult(
                ["pmd"], 0, "Found a 5 line (20 tokens) duplication", "", 0.0)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value="/fake/pmd"), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            return_value=result_command):
                result = run_cpd(cfg)
            self.assertFalse(result.ok)
            self.assertTrue((root / "reports/cpd.txt").is_file())

    def test_run_cpd_no_duplicate_output_returns_ok(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value="/fake/pmd"), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            return_value=CommandResult(
                                ["pmd"], 0, "No duplicates found", "", 0.0)):
                self.assertTrue(run_cpd(cfg).ok)

    def test_run_cpd_nonzero_exit_is_failure_even_if_output_mentions_java(self):
        # 回归：旧实现把输出里含 "No java executable found" 的 rc=5 洗成 SKIPPED。
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            source_text = 'const char* hint = "No java executable found in PATH";'
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value="/fake/pmd"), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            return_value=CommandResult(
                                ["pmd"], 5, source_text, "error", 0.0)):
                result = run_cpd(cfg)
        self.assertFalse(result.skipped)
        self.assertFalse(result.ok)

    def test_run_cpd_empty_source_dir_returns_failure(self):
        with temp_project() as root:
            (root / "src" / "a.cpp").unlink()
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value="/fake/pmd"):
                result = run_cpd(cfg)
        self.assertFalse(result.ok)
        self.assertFalse(result.skipped)

    def test_run_cpd_windows_bat_without_java_returns_skipped(self):
        def fake_which(name):
            """pmd.bat 存在但 java 缺失。"""
            return r"C:\pmd\bin\pmd.BAT" if name == "pmd" else None

        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            side_effect=fake_which):
                result = run_cpd(cfg)
        self.assertTrue(result.skipped)

    def test_run_cpd_windows_native_pmd_needs_no_java(self):
        def fake_which(name):
            """原生 pmd.exe 存在、java 缺失。"""
            return r"C:\pmd\bin\pmd.exe" if name == "pmd" else None

        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            return_value=CommandResult(
                                ["pmd"], 0, "No duplicates found", "", 0.0)):
                result = run_cpd(cfg)
        self.assertFalse(result.skipped)
        self.assertTrue(result.ok)

    def test_run_cpd_pmd_disappears_after_precheck_returns_skipped(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            side_effect=["/fake/pmd", None]):
                result = run_cpd(cfg)
        self.assertTrue(result.skipped)

    def test_run_cpd_glob_excludes_expand_to_matched_paths(self):
        with temp_project() as root:
            write_text(root / "src" / "skip" / "x.cpp", "int x;\n")
            body = BASE.replace(
                "[cpd]\nenabled = true\ndirs = [\"src\"]\n",
                "[cpd]\nenabled = true\ndirs = [\"src\"]\n"
                "excludes = [\"src/skip/*.cpp\"]\n")
            cfg = load_config_text(root, body)
            commands = []

            def fake_run(command, **kwargs):
                commands.append(list(command))
                return CommandResult(command, 0, "No duplicates found", "", 0.0)

            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value="/fake/pmd"), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            side_effect=fake_run):
                result = run_cpd(cfg)
        excluded = [item for item in commands[0]
                    if item.startswith("--exclude=")]
        self.assertEqual(len(excluded), 1)
        self.assertTrue(excluded[0].endswith("x.cpp"))
        self.assertTrue(result.ok)

    def test_run_cpd_ignore_flags_and_excludes_are_passed(self):
        # 传给 pmd 的 argv 是外部工具调用契约（忽略标识符/字面量、排除路径）。
        with temp_project() as root:
            body = BASE.replace(
                "[cpd]\nenabled = true\ndirs = [\"src\"]\n",
                "[cpd]\nenabled = true\ndirs = [\"src\"]\n"
                "ignore_identifiers = true\nignore_literals = true\n"
                "excludes = [\"src/skip\"]\n")
            cfg = load_config_text(root, body)
            commands = []

            def fake_run(command, **kwargs):
                commands.append(list(command))
                return CommandResult(command, 0, "No duplicates found", "", 0.0)

            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value="/fake/pmd"), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            side_effect=fake_run):
                result = run_cpd(cfg)
        cmd = commands[0]
        self.assertIn("--ignore-identifiers", cmd)
        self.assertIn("--ignore-literals", cmd)
        self.assertTrue(any(item.startswith("--exclude=") for item in cmd))
        self.assertTrue(result.ok)

if __name__ == "__main__":
    unittest.main()
