# -*- coding: utf-8 -*-
"""ci/command 的单元测试。"""

from pathlib import Path
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock


from cxx_tools.ci import command
from tests.support.ci.fakes import FakeProcess


class TestCommand(unittest.TestCase):
    """命令显示、执行结果与日志落盘的公开行为。"""

    def test_display_command_quotes_arguments_with_spaces(self):
        text = command.display_command(["a b", "c"])
        if os.name == "nt":
            # Windows 展示用 list2cmdline 的双引号风格。
            self.assertEqual(text, '"a b" c')
        else:
            self.assertIn("'a b'", text)

    def test_run_command_success_returns_true_and_writes_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            process = FakeProcess(returncode=0,
                                  stdout=b"normal\nwarning: w\n")
            with mock.patch("subprocess.Popen", return_value=process):
                ok = command.run_command(
                    ["fake"], tmp, {}, "build", tmp, mode="warnings",
                    log_dir=tmp, log_name="build")
            self.assertTrue(ok)
            self.assertTrue((Path(tmp) / "build.log").is_file())

    def test_run_command_missing_executable_returns_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("subprocess.Popen", side_effect=OSError("missing")):
                ok = command.run_command(["missing"], tmp, {}, "build", tmp)
        self.assertFalse(ok)

    def test_display_command_windows_uses_list2cmdline_style(self):
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True):
            text = command.display_command(["C:\\a b\\tool.exe", "c"])
        self.assertEqual(text, '"C:\\a b\\tool.exe" c')
        self.assertNotIn("'", text)

    def test_display_command_returns_shell_string(self):
        self.assertEqual(command.display_command("make all"), "make all")

    def test_resolved_command_uses_merged_path_on_windows(self):
        """CI-1：Windows 的 CreateProcess 不读子进程 PATH，执行前先解析绝对路径。"""
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch.object(
                command, "which",
                return_value="C:\\tools\\fake-cmake.cmd") as which_mock:
            resolved = command._resolved_command(
                ("fake-cmake", "src"), {"Path": "bin\\tools"})
        self.assertEqual(("C:\\tools\\fake-cmake.cmd", "src"), resolved)
        self.assertEqual("bin\\tools", which_mock.call_args.kwargs["path"])

    def test_resolved_command_keeps_name_when_not_found_on_windows(self):
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch.object(
                command, "which", return_value=None):
            self.assertEqual(("missing", "-x"),
                             command._resolved_command(
                                 ("missing", "-x"), {"PATH": "bin"}))

    def test_resolved_command_does_not_resolve_on_posix(self):
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, False), mock.patch.object(
                command, "which") as which_mock:
            self.assertEqual(("cmake", "-S"),
                             command._resolved_command(("cmake", "-S"),
                                                       {"PATH": "bin"}))
        which_mock.assert_not_called()

    def test_resolved_command_keeps_shell_string_and_paths(self):
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch.object(
                command, "which") as which_mock:
            self.assertEqual("cmake --build .",
                             command._resolved_command("cmake --build .",
                                                       {"PATH": "bin"}))
            self.assertEqual(("C:\\tools\\cmake.exe",),
                             command._resolved_command(
                                 ("C:\\tools\\cmake.exe",), {"PATH": "bin"}))
            self.assertEqual(("toolbin\\cmake.exe",),
                             command._resolved_command(
                                 ("toolbin\\cmake.exe",), {"PATH": "bin"}))
        which_mock.assert_not_called()

    def test_run_command_notes_working_directory_outside_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "sub")
            os.makedirs(sub)
            process = FakeProcess(returncode=0, stdout=b"")
            with mock.patch("subprocess.Popen", return_value=process), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(
                    command.run_command(["fake"], sub, {}, "build", tmp))

    def test_run_command_test_stage_filters_skip_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            process = FakeProcess(returncode=0, stdout=b"PASS\nSKIP x\n")
            with mock.patch("subprocess.Popen", return_value=process):
                self.assertTrue(command.run_command(
                    ["fake"], tmp, {}, "test", tmp, mode="skipped"))

    def test_run_command_ctest_no_tests_is_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok = command.run_command(
                [sys.executable, "-c", "print('No tests were found!!!')"],
                tmp, {}, "test", tmp, fail_on_no_tests=True)
        self.assertFalse(ok)

    def test_run_command_ctest_no_tests_message_is_not_exit_code_failure(self):
        """CI-6：零用例判失败时不能打印 "command failed with exit code 0"。"""
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                ok = command.run_command(
                    [sys.executable, "-c",
                     "print('No tests were found!!!')"],
                    tmp, {}, "test", tmp, fail_on_no_tests=True)
            text = out.getvalue()
        self.assertFalse(ok)
        self.assertIn("command reported no tests (exit code 0)", text)
        self.assertNotIn("command failed with exit code 0", text)

    def test_run_command_failure_writes_log_and_returns_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            process = FakeProcess(returncode=1, stdout=b"boom\n")
            with mock.patch("subprocess.Popen", return_value=process):
                ok = command.run_command(
                    ["fake"], tmp, {}, "build", tmp,
                    log_dir=tmp, log_name="build")
            self.assertFalse(ok)
            self.assertTrue((Path(tmp) / "build.log").is_file())


if __name__ == "__main__":
    unittest.main()
