# -*- coding: utf-8 -*-
"""ci/steps 的单元测试。"""

from pathlib import Path
import os
import unittest


from cxx_tools.common.buildtools import jobs_args
from cxx_tools.ci import steps
from cxx_tools.ci.errors import StageError


class TestSteps(unittest.TestCase):
    """命令构造与产物展开的公开行为。"""

    def test_jobs_args_appends_for_make_and_skips_nmake(self):
        self.assertEqual(jobs_args(["--"], 2, "make"), ["--", "-j2"])
        self.assertEqual(jobs_args([], 0, "make"), [])
        self.assertEqual(jobs_args(["--"], 4, "nmake"), ["--"])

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

    def test_jobs_args_strips_exe_suffix(self):
        self.assertEqual(jobs_args([], 4, "mingw32-make.exe"), ["-j4"])

    def test_jobs_args_strips_cmd_and_bat_suffixes(self):
        """CI2-4：[tools] make 写成 .cmd/.bat 时仍按 make 系追加 -jN。"""
        for tool in ("/opt/bin/make.cmd", "/opt/bin/make.bat",
                     "/opt/bin/mingw32-make.exe", "/opt/bin/gmake.cmd",
                     "/opt/bin/jom.bat"):
            with self.subTest(tool=tool):
                self.assertEqual(["-j4"], jobs_args([], 4, tool))
        for tool in ("/opt/bin/nmake.exe", "/opt/bin/make.cmd.bak"):
            with self.subTest(tool=tool):
                self.assertEqual([], jobs_args([], 4, tool))

    def test_build_units_includes_test_project(self):
        cfg = {
            "build": "build",
            "build_system": "cmake",
            "project_file": "CMakeLists.txt",
            "configure_args": [],
            "build_args": [],
            "test_project": {
                "build_dir": "build-tests",
                "build_system": "qmake",
                "project_file": "tests/tests.pro",
                "configure_args": ["CONFIG+=debug"],
                "build_args": ["-k"],
            },
        }
        units = steps.build_units(cfg)
        self.assertEqual([unit.label for unit in units],
                         ["main", "test_project"])
        self.assertEqual(units[1].build_dir, "build-tests")
        self.assertEqual(units[1].build_system, "qmake")
        self.assertEqual(units[1].configure_args, ["CONFIG+=debug"])
        self.assertEqual(units[1].build_args, ["-k"])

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
