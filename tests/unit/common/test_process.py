# -*- coding: utf-8 -*-
"""``cxx_tools.common.process`` 的单元测试。

合并前 audit 的 process、ci 的 common.script、pkg 的命令执行适配各
有一份进程执行实现；现在都落到 common.process。本文件覆盖一次性命令、
脚本执行器（argv 校验/超时/进程树收尾）与结果解码。
"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import process
from cxx_tools.common.process import (EXIT_COMMAND_MISSING, EXIT_TIMEOUT,
                                      CommandResult, run_command,
                                      run_shell_command, run_script, split_args)
from tests.support.ci.fakes import FakeProcess
from tests.support.pkg.fake_host import fake_host


class TestCommandResult(unittest.TestCase):
    """结果对象的公开行为。"""

    def test_output_merges_stdout_and_stderr(self):
        result = CommandResult(["cmd"], 0, "out", "err", 0.0)
        self.assertEqual(result.output, "out\nerr")

    def test_ok_follows_returncode(self):
        self.assertTrue(CommandResult([], 0, "", "", 0.0).ok)
        self.assertFalse(CommandResult([], 1, "", "", 0.0).ok)


class TestRunCommand(unittest.TestCase):
    """一次性子进程：返回值、解码与时间线。"""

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
        result = run_command(["no-such-executable-for-cxx-tools"])
        self.assertEqual(result.returncode, EXIT_COMMAND_MISSING)

    def test_run_command_windows_gbk_stdout_decodes(self):
        script = ("import sys; "
                  "sys.stdout.buffer.write('中文诊断'.encode('gbk'))")
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
             mock.patch(
                 "cxx_tools.common.host.locale.getpreferredencoding",
                 return_value="cp936"):
            result = run_command([sys.executable, "-c", script])
        self.assertEqual(result.stdout, "中文诊断")

    def test_run_command_timeout_returns_124(self):
        script = "import time; time.sleep(5)"
        result = run_command([sys.executable, "-c", script], timeout=1)
        self.assertEqual(result.returncode, EXIT_TIMEOUT)


class TestRunScript(unittest.TestCase):
    """扩展脚本执行器：argv 校验、无 shell、结果解码。"""

    def test_run_returns_decoded_stdout_stderr_and_code(self):
        fake = FakeProcess(returncode=0, stdout=b"out\n", stderr=b"err\n")
        with mock.patch.object(process.subprocess, "Popen",
                               return_value=fake) as popen:
            code, stdout, stderr = run_script(
                ["python3", "tool.py", "--check"], tempfile.gettempdir(), 10)
        self.assertEqual((code, stdout, stderr), (0, "out\n", "err\n"))
        self.assertFalse(popen.call_args.kwargs.get("shell", False))
        self.assertEqual(popen.call_args.args[0],
                         ["python3", "tool.py", "--check"])

    def test_run_reports_missing_command(self):
        with mock.patch.object(process.subprocess, "Popen",
                               side_effect=OSError("missing")):
            code, stdout, stderr = run_script(
                ["missing"], tempfile.gettempdir(), 10)
        self.assertEqual(code, EXIT_COMMAND_MISSING)
        self.assertEqual(stdout, "")
        self.assertIn("cannot execute missing", stderr)

    def test_run_rejects_non_argv_and_bad_timeout(self):
        for command, timeout in (
                ("python3 tool.py", 10),
                ([], 10),
                (["python3"], 0),
                (["python3"], -1)):
            with self.assertRaises(ValueError):
                run_script(command, tempfile.gettempdir(), timeout)


class TestScriptTermination(unittest.TestCase):
    """超时与进程树清理的公开行为。"""

    def test_posix_terminate_kills_process_group(self):
        fake = mock.Mock(pid=123)
        with mock.patch.object(process.os, "name", "posix"), \
                mock.patch.object(process.os, "getpgid",
                                  return_value=123, create=True) as getpgid, \
                mock.patch.object(process.os, "killpg",
                                  create=True) as killpg, \
                mock.patch.object(process.signal, "SIGKILL", 9, create=True):
            process._terminate(fake)
        getpgid.assert_called_once_with(123)
        killpg.assert_called_once_with(123, 9)

    def test_windows_terminate_uses_taskkill_tree(self):
        fake = mock.Mock(pid=456)
        with mock.patch.object(process.os, "name", "nt"), \
                mock.patch.object(process.subprocess, "call",
                                  return_value=0) as call:
            process._terminate(fake)
        command = call.call_args.args[0]
        self.assertEqual(command[0], "taskkill")
        self.assertIn("/T", command)
        self.assertIn("/F", command)
        self.assertEqual(command[-1], "456")
        fake.kill.assert_not_called()

    def test_windows_terminate_falls_back_to_kill(self):
        fake = mock.Mock(pid=789)
        with mock.patch.object(process.os, "name", "nt"), \
                mock.patch.object(process.subprocess, "call",
                                  side_effect=OSError("missing")):
            process._terminate(fake)
        fake.kill.assert_called_once()

    def test_run_timeout_returns_124_and_terminates(self):
        class TimeoutProcess(object):
            pid = 99

            def __init__(self):
                self.timed_out = False

            def communicate(self, input=None, timeout=None):
                if not self.timed_out:
                    self.timed_out = True
                    raise process.subprocess.TimeoutExpired(["x"], 5)
                return b"partial", b"err"

            def kill(self):
                pass

        fake = TimeoutProcess()
        with mock.patch.object(process.subprocess, "Popen",
                               return_value=fake), \
                mock.patch.object(process, "_terminate") as terminate:
            code, stdout, stderr = run_script(
                ["x"], tempfile.gettempdir(), 5)
        self.assertEqual(code, EXIT_TIMEOUT)
        self.assertEqual(stdout, "partial")
        self.assertIn("script timed out after 5s", stderr)
        terminate.assert_called_once_with(fake)


if __name__ == "__main__":
    unittest.main()


class TestSplitArgs(unittest.TestCase):
    """平台感知的参数文本拆分（cmake_args/make_args 的公开约定）。"""

    def test_empty_text_returns_empty_list(self):
        """空文本/纯空白返回空列表。"""
        self.assertEqual([], split_args(""))
        self.assertEqual([], split_args("   \t  "))

    def test_posix_uses_shell_semantics(self):
        """POSIX：引号内空格保持一个参数，反斜杠按 shell 转义。"""
        with fake_host(False):
            self.assertEqual(["-DFOO=a b", "-DBAR=1"],
                             split_args('-DFOO="a b" -DBAR=1'))
            self.assertEqual(["/opt/Qt"], split_args("/opt/Qt"))

    def test_windows_keeps_backslashes_in_paths(self):
        """Windows：反斜杠路径不被当转义符删掉（回归点）。"""
        with fake_host(True):
            self.assertEqual(
                [r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3\msvc2019_64",
                 "-DFOO=1"],
                split_args(r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3\msvc2019_64 "
                           r"-DFOO=1"))
            self.assertNotIn("-DCMAKE_PREFIX_PATH=C:Qt6.12.3msvc2019_64",
                             split_args(r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3"
                                        r"\msvc2019_64"))

    def test_windows_quoted_path_with_spaces(self):
        """Windows：双引号包住含空格路径时引号被去掉、参数保持完整。"""
        with fake_host(True):
            self.assertEqual(
                [r"-DCMAKE_PREFIX_PATH=C:\Program Files\Qt", "-DFOO=1"],
                split_args(r'-DCMAKE_PREFIX_PATH="C:\Program Files\Qt" '
                           r"-DFOO=1"))

    def test_windows_separated_define_keeps_backslashes(self):
        """Windows：-D 与值分开写时值里的反斜杠保留。"""
        with fake_host(True):
            self.assertEqual(["-D", r"CMAKE_INSTALL_PREFIX=C:\stage\demo"],
                             split_args(r"-D CMAKE_INSTALL_PREFIX=C:\stage\demo"))

    def test_windows_trailing_backslashes_and_literal_quote(self):
        """Windows：结尾反斜杠原样保留，反斜杠+引号按字面量引号处理。"""
        with fake_host(True):
            self.assertEqual([r"-DPATH=C:\Qt\\"],
                             split_args(r"-DPATH=C:\Qt\\"))
            self.assertEqual([r'-DNAME=C:\Qt\x"'],
                             split_args(r'-DNAME=C:\Qt\x\"'))

    def test_make_args_style_tokens(self):
        """make_args 常见形态（VERBOSE=1/-jN）两端都正常拆分。"""
        for windows in (False, True):
            with fake_host(windows):
                self.assertEqual(["VERBOSE=1", "-j4"],
                                 split_args("VERBOSE=1 -j4"))

    def test_unbalanced_quote_is_lenient(self):
        """引号不配对时不抛异常，按尽量拆分返回（不中断打包）。"""
        with fake_host(False):
            self.assertEqual(['-DFOO="a', "b"], split_args('-DFOO="a b'))
        with fake_host(True):
            self.assertEqual(["-DFOO=a b"], split_args('-DFOO="a b'))


if __name__ == "__main__":
    unittest.main()
