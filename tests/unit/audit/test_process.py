# -*- coding: utf-8 -*-
"""``cxx_tools.audit.process`` 的单元测试。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.process import (EXIT_COMMAND_MISSING, EXIT_TIMEOUT,
                               CommandResult, run_command, run_shell_command)


class TestProcess(unittest.TestCase):
    """子进程执行、输出解码与退出码约定。"""

    def test_command_result_output_merges_stdout_and_stderr(self):
        result = CommandResult(["cmd"], 0, "out", "err", 0.0)
        self.assertEqual(result.output, "out\nerr")

    def test_command_result_ok_follows_returncode(self):
        self.assertTrue(CommandResult([], 0, "", "", 0.0).ok)
        self.assertFalse(CommandResult([], 1, "", "", 0.0).ok)

    def test_run_command_python_script_returns_stdout(self):
        result = run_command(
            [sys.executable, "-c", "print('hello')"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "hello")

    def test_run_shell_command_quoted_script_executes(self):
        result = run_shell_command('echo "a b"')
        self.assertEqual(result.returncode, 0)
        self.assertIn("a b", result.output)

    def test_run_shell_command_quoted_executable_path_executes(self):
        script = '"{0}" -c "print(\'quoted-ok\')"'.format(sys.executable)
        result = run_shell_command(script)
        self.assertEqual(result.returncode, 0)
        self.assertIn("quoted-ok", result.output)

    def test_run_shell_command_nonzero_exit_is_reported(self):
        self.assertEqual(run_shell_command("exit 7").returncode, 7)

    def test_run_command_crlf_stdout_is_normalized(self):
        script = "import sys; sys.stdout.buffer.write(b'a\\r\\nb\\r\\n')"
        result = run_command([sys.executable, "-c", script])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.output, "a\nb")

    def test_run_command_missing_executable_returns_127(self):
        result = run_command(["no-such-executable-for-cxx-audit"])
        self.assertEqual(result.returncode, EXIT_COMMAND_MISSING)

    def test_run_command_windows_gbk_stdout_decodes(self):
        script = ("import sys; "
                  "sys.stdout.buffer.write('中文诊断'.encode('gbk'))")
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
             mock.patch("cxx_tools.audit.process.locale.getpreferredencoding",
                        return_value="cp936"):
            result = run_command([sys.executable, "-c", script])
        self.assertEqual(result.stdout, "中文诊断")

    def test_run_command_timeout_returns_124(self):
        script = "import time; time.sleep(5)"
        result = run_command([sys.executable, "-c", script], timeout=1)
        self.assertEqual(result.returncode, EXIT_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
