# -*- coding: utf-8 -*-
"""ci_tool/steps 的单元测试。"""

from pathlib import Path
import os
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci import steps
from cxx_tools.ci.errors import StageError


class TestSteps(unittest.TestCase):
    """命令构造与产物展开的公开行为。"""

    def test_jobs_args_appends_for_make_and_skips_nmake(self):
        self.assertEqual(steps.jobs_args(["--"], 2, "make"), ["--", "-j2"])
        self.assertEqual(steps.jobs_args([], 0, "make"), [])
        self.assertEqual(steps.jobs_args(["--"], 4, "nmake"), ["--"])

    def test_command_executable_only_checks_bare_path_names(self):
        self.assertEqual(steps.command_executable(["sh", "-c", "true"]), "sh")
        self.assertIsNone(steps.command_executable("sh -c true"))
        self.assertIsNone(steps.command_executable(["./build.sh"]))
        self.assertIsNone(steps.command_executable([]))

    def test_as_command_keeps_shell_string(self):
        self.assertEqual(steps.as_command("make all"), "make all")
        self.assertEqual(steps.as_command(["make", "all"]), ("make", "all"))

    def test_expand_executables_dry_run_returns_patterns(self):
        self.assertEqual(steps.expand_executables(["build/app"], "/root", False),
                         ["build/app"])

    def test_expand_executables_raises_when_required_and_missing(self):
        with self.assertRaises(StageError):
            steps.expand_executables(["missing_*"], os.getcwd(), True)

    def test_jobs_args_strips_exe_suffix_on_windows(self):
        from tests.support.ci.fakes import FakeWindowsHost
        with FakeWindowsHost(steps.host, True):
            self.assertEqual(steps.jobs_args([], 4, "mingw32-make.exe"),
                             ["-j4"])

    def test_build_units_includes_test_project(self):
        units = steps.build_units({"test_project": {"x": 1}})
        self.assertEqual([label for label, _unit in units],
                         ["main", "test_project"])

    def test_expand_executables_expands_existing_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app"
            target.write_text("", encoding="utf-8")
            os.chmod(str(target), 0o755)
            self.assertEqual(
                steps.expand_executables(["app"], tmp, True), [str(target)])

    def test_expand_executables_deduplicates_matching_patterns(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app"
            target.write_text("", encoding="utf-8")
            os.chmod(str(target), 0o755)
            self.assertEqual(
                steps.expand_executables(["app", "app"], tmp, True),
                [str(target)])

    def test_expand_executables_raises_when_no_file_matches(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(StageError):
                steps.expand_executables(["missing"], tmp, True)

    def test_expand_executables_raises_when_file_not_executable(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app"
            target.write_text("", encoding="utf-8")
            with mock.patch.object(steps.host, "is_executable",
                                   return_value=False):
                with self.assertRaises(StageError):
                    steps.expand_executables(["app"], tmp, True)

    def test_expand_executables_adds_exe_suffix_on_windows(self):
        import tempfile
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app.exe"
            target.write_text("", encoding="utf-8")
            with FakeWindowsHost(steps.host, True), mock.patch.object(
                    steps.host, "exe_suffix", return_value=".exe"):
                self.assertEqual(
                    steps.expand_executables(["app"], tmp, True), [str(target)])


if __name__ == "__main__":
    unittest.main()
