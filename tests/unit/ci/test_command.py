# -*- coding: utf-8 -*-
"""ci/command 的单元测试。"""

from pathlib import Path
import os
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

    def test_run_command_notes_working_directory_outside_root(self):
        import contextlib
        import io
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
            process = FakeProcess(returncode=0,
                                  stdout=b"No tests were found!!!\n")
            with mock.patch("subprocess.Popen", return_value=process):
                ok = command.run_command(
                    ["ctest"], tmp, {}, "test", tmp,
                    fail_on_no_tests=True)
        self.assertFalse(ok)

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
