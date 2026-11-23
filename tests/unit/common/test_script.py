# -*- coding: utf-8 -*-
"""common.script 的单元测试：argv 校验、无 shell、结果解码。"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import script
from tests.support.ci.fakes import FakeProcess


class TestScript(unittest.TestCase):
    """扩展脚本执行器的公开契约。"""

    def test_run_returns_decoded_stdout_stderr_and_code(self):
        process = FakeProcess(returncode=0, stdout=b"out\n", stderr=b"err\n")
        with mock.patch.object(script.subprocess, "Popen",
                               return_value=process) as popen:
            code, stdout, stderr = script.run_script(
                ["python3", "tool.py", "--check"], tempfile.gettempdir(), 10)
        self.assertEqual((code, stdout, stderr), (0, "out\n", "err\n"))
        self.assertFalse(popen.call_args.kwargs.get("shell", False))
        self.assertEqual(popen.call_args.args[0],
                         ["python3", "tool.py", "--check"])

    def test_run_reports_missing_command(self):
        with mock.patch.object(script.subprocess, "Popen",
                               side_effect=OSError("missing")):
            code, stdout, stderr = script.run_script(
                ["missing"], tempfile.gettempdir(), 10)
        self.assertEqual(code, script.EXIT_COMMAND_MISSING)
        self.assertEqual(stdout, "")
        self.assertIn("cannot execute missing", stderr)

    def test_run_rejects_non_argv_and_bad_timeout(self):
        for command, timeout in (
                ("python3 tool.py", 10),
                ([], 10),
                (["python3"], 0),
                (["python3"], -1)):
            with self.assertRaises(ValueError):
                script.run_script(
                    command, tempfile.gettempdir(), timeout)


class TestScriptTermination(unittest.TestCase):
    """超时与进程树清理的公开行为。"""

    def test_posix_terminate_kills_process_group(self):
        # Windows 的 os 没有 getpgid/killpg：用 create=True 造出属性，配合
        # 把 os.name 换成 posix 来覆盖 POSIX 分支（Windows 分支由 taskkill
        # 用例覆盖）。
        process = mock.Mock(pid=123)
        # Windows 的 os 没有 getpgid/killpg、signal 也没有 SIGKILL：都按
        # POSIX 语义创造出来，配合 os.name="posix" 覆盖 POSIX 分支
        # （Windows 分支由 taskkill 用例覆盖）。
        with mock.patch.object(script.os, "name", "posix"), \
                mock.patch.object(script.os, "getpgid",
                                 return_value=123, create=True) as getpgid, \
                mock.patch.object(script.os, "killpg",
                                  create=True) as killpg, \
                mock.patch.object(script.signal, "SIGKILL", 9, create=True):
            script._terminate(process)
        getpgid.assert_called_once_with(123)
        killpg.assert_called_once_with(123, 9)

    def test_windows_terminate_uses_taskkill_tree(self):
        process = mock.Mock(pid=456)
        with mock.patch.object(script.os, "name", "nt"), \
                mock.patch.object(script.subprocess, "call",
                                 return_value=0) as call:
            script._terminate(process)
        command = call.call_args.args[0]
        self.assertEqual(command[0], "taskkill")
        self.assertIn("/T", command)
        self.assertIn("/F", command)
        self.assertEqual(command[-1], "456")
        process.kill.assert_not_called()

    def test_windows_terminate_falls_back_to_kill(self):
        process = mock.Mock(pid=789)
        with mock.patch.object(script.os, "name", "nt"), \
                mock.patch.object(script.subprocess, "call",
                                 side_effect=OSError("missing")):
            script._terminate(process)
        process.kill.assert_called_once()

    def test_run_timeout_returns_124_and_terminates(self):
        class TimeoutProcess(object):
            pid = 99

            def __init__(self):
                self.timed_out = False

            def communicate(self, input=None, timeout=None):
                if not self.timed_out:
                    self.timed_out = True
                    raise script.subprocess.TimeoutExpired(["x"], 5)
                return b"partial", b"err"

            def kill(self):
                pass

        process = TimeoutProcess()
        with mock.patch.object(script.subprocess, "Popen",
                               return_value=process), \
                mock.patch.object(script, "_terminate") as terminate:
            code, stdout, stderr = script.run_script(["x"], tempfile.gettempdir(), 5)
        self.assertEqual(code, script.EXIT_TIMEOUT)
        self.assertEqual(stdout, "partial")
        self.assertIn("script timed out after 5s", stderr)
        terminate.assert_called_once_with(process)


if __name__ == "__main__":
    unittest.main()
