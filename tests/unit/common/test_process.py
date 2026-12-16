# -*- coding: utf-8 -*-
"""``cxx_tools.common.process`` 的单元测试。

合并前 audit 的 process、ci 的 common.script、pkg 的命令执行适配各
有一份进程执行实现；现在都落到 common.process。本文件覆盖一次性命令、
脚本执行器（argv 校验/超时/进程树收尾）与结果解码。
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock


from cxx_tools.common import process
from cxx_tools.common.process import (EXIT_CANNOT_EXECUTE,
                                      EXIT_COMMAND_MISSING, EXIT_TIMEOUT,
                                      CommandResult, run_capture, run_command,
                                      run_script, split_args)
from tests.support.ci.fakes import FakeProcess
from tests.support.pkg.fake_host import fake_host


class TestCommandResult(unittest.TestCase):
    """结果对象的公开行为。"""

    def test_output_merges_stdout_and_stderr(self):
        result = CommandResult(["cmd"], 0, "out", "err", 0.0)
        self.assertEqual(result.output, "out\nerr")

    def test_output_uses_single_newline_between_streams(self):
        """stdout 以换行结尾时只保留一个换行，不插入多余空行（回归）。"""
        self.assertEqual(
            "out\nerr",
            CommandResult(["cmd"], 1, "out\n", "err\n", 0.0).output)
        self.assertEqual(
            "out\nerr",
            CommandResult(["cmd"], 1, "out", "err", 0.0).output)

    def test_output_with_single_stream(self):
        """只有一侧有输出时不做任何拼接。"""
        self.assertEqual(
            "out", CommandResult(["cmd"], 1, "out\n", "", 0.0).output)
        self.assertEqual(
            "err", CommandResult(["cmd"], 1, "", "err\n", 0.0).output)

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

    def test_windows_batch_entry_is_normalized(self):
        with mock.patch.object(
                process.host, "is_windows", return_value=True):
            self.assertEqual(
                process._normalize_batch_path(
                    ["C:/tmp/tool.cmd", "--flag"]),
                ["C:\\tmp\\tool.cmd", "--flag"])
            self.assertEqual(
                process._normalize_batch_path(
                    ["C:/tmp/tool.exe", "--flag"]),
                ["C:/tmp/tool.exe", "--flag"])

    def test_batch_command_quotes_cmd_metacharacters(self):
        with mock.patch.object(
                process.host, "is_windows", return_value=True):
            line = process._batch_command(
                ["C:/tmp/tool.cmd", "--header-filter=^(A|B)$",
                 '--config={"Checks":"-*"}'])
        self.assertIn('"C:\\tmp\\tool.cmd"', line)
        self.assertIn('"--header-filter=^(A|B)$"', line)
        # 含双引号的参数同样整体加引号，内部引号按批处理规则写成两个
        # 引号，否则 cmd 不闭合引号后会把后续参数并进同一 argv。
        self.assertIn('"--config={""Checks"":""-*""}"', line)

    def test_batch_command_doubles_trailing_backslash(self):
        """参数以反斜杠结尾时加倍，收尾引号才不会被转义掉。"""
        with mock.patch.object(
                process.host, "is_windows", return_value=True):
            line = process._batch_command(
                ["C:/tmp/tool.cmd", "C:\\Program Files\\Qt\\", "x"])
        self.assertIn('"C:\\Program Files\\Qt\\\\"', line)
        self.assertIn('"x"', line)

    def test_batch_command_escapes_embedded_quote_without_space(self):
        """无空格但含双引号的参数也整体加引号并转义内部引号。"""
        with mock.patch.object(
                process.host, "is_windows", return_value=True):
            line = process._batch_command(["C:/tmp/tool.cmd", 'quo"te'])
        self.assertIn('"quo""te"', line)

    def test_run_command_crlf_stdout_is_normalized(self):
        script = "import sys; sys.stdout.buffer.write(b'a\\r\\nb\\r\\n')"
        result = run_command([sys.executable, "-c", script])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.output, "a\nb")

    def test_run_command_can_keep_raw_newlines(self):
        script = "import sys; sys.stdout.buffer.write(b'a\\r\\nb\\r\\n')"
        result = run_command([sys.executable, "-c", script],
                             normalize_newlines=False)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "a\r\nb\r\n")

    def test_run_command_feeds_input_text_to_stdin(self):
        script = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
        result = run_command([sys.executable, "-c", script],
                             input_text="中文输入\n")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "中文输入\n")

    def test_run_command_replaces_undecodable_output(self):
        script = "import sys; sys.stdout.buffer.write(b'\\xff\\n')"
        result = run_command([sys.executable, "-c", script])
        self.assertEqual(result.returncode, 0)
        self.assertIn("\ufffd", result.stdout)

    def test_run_command_missing_executable_returns_127(self):
        result = run_command(["no-such-executable-for-cxx-tools"])
        self.assertEqual(result.returncode, EXIT_COMMAND_MISSING)

    def test_run_command_nul_argument_returns_cannot_execute(self):
        """argv 含 NUL 时 subprocess 抛 ValueError，必须收敛为 126 结果。"""
        result = run_command([sys.executable + "\0", "--version"])
        self.assertEqual(result.returncode, EXIT_CANNOT_EXECUTE)
        self.assertIn("cannot execute", result.stderr)
        self.assertIn("null", result.stderr.lower())

    def test_run_command_windows_gbk_stdout_decodes(self):
        script = ("import sys; "
                  "sys.stdout.buffer.write('中文诊断'.encode('gbk'))")
        # 回退编码取 locale.getencoding()（不受 UTF-8 模式影响）；同时保留
        # getpreferredencoding 补丁，覆盖旧解释器上的回退实现。
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
             mock.patch(
                 "cxx_tools.common.host.locale.getencoding",
                 return_value="cp936", create=True), \
             mock.patch(
                 "cxx_tools.common.host.locale.getpreferredencoding",
                 return_value="cp936"):
            result = run_command([sys.executable, "-c", script])
        self.assertEqual(result.stdout, "中文诊断")

    def test_run_command_timeout_returns_124(self):
        script = "import time; time.sleep(5)"
        result = run_command([sys.executable, "-c", script], timeout=1)
        self.assertEqual(result.returncode, EXIT_TIMEOUT)

    @unittest.skipIf(os.name == "nt", "POSIX 路径语义")
    def test_run_command_missing_cwd_returns_126(self):
        """cwd 不存在属于"无法执行"（126），不是"命令不存在"（127）。"""
        result = run_command([sys.executable, "--version"],
                             cwd="/no/such/dir-for-cxx-tools")
        self.assertEqual(EXIT_CANNOT_EXECUTE, result.returncode)
        self.assertIn("working directory does not exist", result.stderr)
        self.assertNotIn("command not found", result.stderr)

    def test_run_command_file_cwd_message_is_not_directory(self):
        """cwd 是已存在的普通文件时，文案要区分"不是目录"（回归）。"""
        with tempfile.TemporaryDirectory() as tmp:
            blocker = os.path.join(tmp, "blocker")
            with open(blocker, "w", encoding="utf-8") as stream:
                stream.write("x")
            result = run_command([sys.executable, "--version"], cwd=blocker)
        self.assertEqual(EXIT_CANNOT_EXECUTE, result.returncode)
        self.assertIn("is not a directory", result.stderr)
        self.assertNotIn("does not exist", result.stderr)

    def test_run_command_timeout_with_input_returns_124(self):
        """带 stdin 文本超时也正常收敛（重试通信时不能再传 input）。"""
        script = "import sys, time; sys.stdin.read(); time.sleep(5)"
        result = run_command([sys.executable, "-c", script],
                             input_text="payload", timeout=1)
        self.assertEqual(EXIT_TIMEOUT, result.returncode)
        self.assertIn("[timeout]", result.stderr)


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

    def test_run_nul_argument_reports_missing_command(self):
        """argv 含 NUL 时 Popen 抛 ValueError，按"无法启动"返回 127。"""
        code, stdout, stderr = run_script(
            [sys.executable + "\0"], tempfile.gettempdir(), 10)
        self.assertEqual(code, EXIT_COMMAND_MISSING)
        self.assertEqual(stdout, "")
        self.assertIn("cannot execute", stderr)
        self.assertIn("null", stderr.lower())


class TestRunCapture(unittest.TestCase):
    """run_capture：合并输出与"无法启动"的单一异常契约。"""

    def test_run_capture_returns_code_and_output(self):
        code, output = run_capture(
            [sys.executable, "-c", "import sys; print('out'); "
             "sys.stderr.write('err\\n')"])
        self.assertEqual(code, 0)
        self.assertIn("out", output)
        self.assertIn("err", output)

    def test_run_capture_nul_argument_raises_os_error(self):
        """argv 含 NUL 时把 subprocess 的 ValueError 收敛为文档约定的 OSError。"""
        with self.assertRaises(OSError) as caught:
            run_capture([sys.executable + "\0"])
        self.assertIn("null", str(caught.exception).lower())

    @unittest.skipIf(os.name == "nt", "POSIX shell 与进程组语义")
    def test_run_capture_does_not_wait_for_background_child(self):
        """正常结束不等命令留下的后台进程关闭 stdout（曾白等 3 秒）。"""
        started = time.monotonic()
        code, _output = run_capture("sh -c 'sleep 3 & exit 0'")
        self.assertEqual(0, code)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_run_capture_interrupt_terminates_process_group(self):
        """被打断时按进程组收掉整棵树，再原样抛出 KeyboardInterrupt。

        验证的是 POSIX 进程组分支（``fake_host(False)`` 模拟）；Windows 宿主
        上 ``signal.SIGKILL`` 不存在，用 ``create=True`` 补齐常量后本用例仍能
        跑同一段收尾逻辑。真实 Windows 分支（taskkill 进程树）由
        :meth:`test_run_capture_interrupt_uses_taskkill_tree` 覆盖。
        """
        class InterruptProcess(object):
            """第一次 communicate 模拟 Ctrl-C，之后正常返回。"""

            pid = 4242
            returncode = -9

            def __init__(self):
                self.communicate_calls = 0
                self.killed = False

            def communicate(self):
                self.communicate_calls += 1
                if self.communicate_calls == 1:
                    raise KeyboardInterrupt()
                return b"", None

            def poll(self):
                return None

            def kill(self):
                self.killed = True

        fake = InterruptProcess()
        with fake_host(False), \
                mock.patch.object(process.subprocess, "Popen",
                                  return_value=fake), \
                mock.patch.object(process.os, "getpgid", return_value=4242,
                                  create=True), \
                mock.patch.object(process.os, "killpg", create=True) as killpg, \
                mock.patch.object(process.signal, "SIGKILL", 9,
                                  create=True):
            with self.assertRaises(KeyboardInterrupt):
                run_capture(["sh", "-c", "sleep 30"])
        killpg.assert_called_once_with(4242, 9)
        self.assertFalse(fake.killed)

    def test_run_capture_interrupt_uses_taskkill_tree(self):
        """Windows 分支被打断时按 PID 调 taskkill 收进程树，不走进程组。"""
        class InterruptProcess(object):
            """第一次 communicate 模拟 Ctrl-C，之后正常返回。"""

            pid = 5353
            returncode = -1

            def __init__(self):
                self.communicate_calls = 0

            def communicate(self):
                self.communicate_calls += 1
                if self.communicate_calls == 1:
                    raise KeyboardInterrupt()
                return b"", None

            def poll(self):
                return None

            def kill(self):
                pass

        fake = InterruptProcess()
        with fake_host(True), \
                mock.patch.object(process.subprocess, "Popen",
                                  return_value=fake), \
                mock.patch.object(process, "_kill_tree_windows",
                                  return_value=True) as taskkill, \
                mock.patch.object(process.os, "killpg",
                                  create=True) as killpg:
            with self.assertRaises(KeyboardInterrupt):
                run_capture(["sh", "-c", "sleep 30"])
        taskkill.assert_called_once_with(5353)
        killpg.assert_not_called()


class TestRunCommandTermination(unittest.TestCase):
    """run_command 超时/中断的进程树收尾（与 run_script 语义一致）。"""

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "Linux /proc 检查孙进程是否残留")
    def test_run_command_timeout_kills_process_tree(self):
        """超时不只杀直接子进程：脚本拉起的 sleep 也不能残留（回归）。"""
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "child.pid")
            result = run_command(
                ["/bin/sh", "-c",
                 "sleep 30 & echo $! > {0}; wait".format(marker)],
                timeout=1)
            self.assertEqual(EXIT_TIMEOUT, result.returncode)
            with open(marker, "r", encoding="utf-8") as stream:
                child_pid = int(stream.read().strip())
            for _ in range(100):
                try:
                    with open("/proc/{0}/stat".format(child_pid), "r",
                              encoding="utf-8") as stream:
                        state = stream.read().rsplit(") ", 1)[1][0]
                except OSError:
                    return
                if state == "Z":
                    return
                time.sleep(0.05)
            self.fail("孙进程仍然存活: {0}".format(child_pid))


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
        with fake_host(True), \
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
        with fake_host(True), \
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

    def test_keyboard_interrupt_terminates_script(self):
        class InterruptProcess(object):
            pid = 789

            def communicate(self, timeout=None):
                raise KeyboardInterrupt()

        fake = InterruptProcess()
        with mock.patch.object(process.subprocess, "Popen",
                               return_value=fake), \
                mock.patch.object(process, "_terminate") as terminate:
            with self.assertRaises(KeyboardInterrupt):
                run_script(["x"], tempfile.gettempdir(), 5)
        terminate.assert_called_once_with(fake)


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
