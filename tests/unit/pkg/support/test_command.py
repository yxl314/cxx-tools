# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.support.command`` 的单元测试：进程适配器与日志设施。"""

import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import contextlib
import unittest
import unittest.mock as mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg import fake_proc
from tests.support.pkg.fake_host import fake_host

from cxx_tools.common.errors import ConfigError
from cxx_tools.pkg.errors import PackError
from cxx_tools.pkg.support import command


class TestCommand(unittest.TestCase):
    """run() 的返回/异常契约与 log/warn/emit 的输出行为。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-command-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        command.set_quiet(False)
        command.close_log_file()
        self.addCleanup(command.close_log_file)
        self.addCleanup(command.set_quiet, False)

    def test_run_returns_output_and_returncode(self):
        """run() 返回 (0, 输出文本)。"""
        code, output = command.run(
            [sys.executable, "-c", "print('hello')"], cwd=self.tmp)
        self.assertEqual(0, code)
        self.assertIn("hello", output)

    def test_run_nonzero_without_check_returns_code(self):
        """check = False 时非零返回码原样返回，不抛异常。"""
        code, _output = command.run(
            [sys.executable, "-c", "raise SystemExit(3)"],
            cwd=self.tmp, check=False)
        self.assertEqual(3, code)

    def test_run_nonzero_with_check_raises_pack_error(self):
        """check = True 时非零返回码收敛为 PackError。"""
        with self.assertRaises(PackError):
            command.run([sys.executable, "-c", "raise SystemExit(3)"],
                        cwd=self.tmp)

    def test_run_missing_executable_raises_pack_error(self):
        """无法启动的命令收敛为 PackError，而不是裸 OSError。"""
        with self.assertRaises(PackError):
            command.run([os.path.join(self.tmp, "definitely-missing")],
                        cwd=self.tmp)

    def test_run_decodes_non_utf8_output_with_replacement(self):
        """非 UTF-8 输出按 UTF-8 宽容解码，不抛解码异常。"""
        code, output = command.run(
            [sys.executable, "-c",
             "import sys; sys.stdout.buffer.write(b'\\xff\\n')"],
            cwd=self.tmp)
        self.assertEqual(0, code)
        self.assertIn("\ufffd", output)

    def test_log_writes_to_stdout(self):
        """log 在非静默时写标准输出。"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            command.log("hello")
        self.assertIn("hello", out.getvalue())

    def test_quiet_suppresses_log_output(self):
        """set_quiet(True) 后普通日志不再写标准输出。"""
        command.set_quiet(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            command.log("hello")
        self.assertEqual("", out.getvalue())

    def test_warn_writes_to_stderr(self):
        """warn 写标准错误，不受 quiet 影响。"""
        command.set_quiet(True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            command.warn("careful")
        self.assertIn("careful", err.getvalue())

    def test_emit_writes_stdout_even_when_quiet(self):
        """emit 输出结果行，不受 quiet 抑制。"""
        command.set_quiet(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            command.emit("result\n")
        self.assertIn("result", out.getvalue())

    def test_log_file_captures_messages(self):
        """--log-file 打开的日志文件包含完整输出。"""
        log = os.path.join(self.tmp, "pkg.log")
        command.set_log_file(log)
        command.set_quiet(True)
        command.log("hello")
        command.close_log_file()
        with open(log, "r", encoding="utf-8") as stream:
            self.assertIn("hello", stream.read())

    def test_invalid_log_directory_raises_config_error(self):
        """日志目录无法创建时是配置错误。"""
        blocker = os.path.join(self.tmp, "blocked")
        with open(blocker, "w", encoding="utf-8") as stream:
            stream.write("x")
        from cxx_tools.common.errors import ConfigError
        with self.assertRaises(ConfigError):
            command.set_log_file(os.path.join(blocker, "pkg.log"))


    def test_run_interrupt_kills_child_process(self):
        """等待输出被中断时杀掉子进程并把异常继续抛出。"""
        process = fake_proc.install(self)
        with self.assertRaises(KeyboardInterrupt):
            command.run([sys.executable, "-c", "pass"])
        self.assertTrue(process.killed)

    def test_run_merges_extra_environment(self):
        """env 覆盖项合并进子进程环境。"""
        _code, output = command.run(
            [sys.executable, "-c",
             "import os; print(os.environ.get('CXX_PKG_TEST_ENV', ''))"],
            env={"CXX_PKG_TEST_ENV": "yes"})
        self.assertIn("yes", output)

    def test_run_quiet_mode_still_returns_output(self):
        """静默模式不打印命令但照常返回输出。"""
        command.set_quiet(True)
        _code, output = command.run(
            [sys.executable, "-c", "print('quiet-output')"])
        self.assertIn("quiet-output", output)

    def test_run_output_without_trailing_newline_is_logged(self):
        """输出末尾没有换行时仍按原文返回。"""
        _code, output = command.run(
            [sys.executable, "-c",
             "import sys; sys.stdout.write('no-newline')"])
        self.assertEqual("no-newline", output)

    def test_run_skips_blank_lines_when_echoing(self):
        """回显时忽略只含空白的行，正常行照常返回。"""
        _code, output = command.run(
            [sys.executable, "-c",
             "import sys; sys.stdout.write('   \\nhello\\n')"])
        self.assertIn("hello", output)

    def test_set_log_file_directory_path_raises_config_error(self):
        """日志路径是目录时收敛为 ConfigError。"""
        with self.assertRaises(ConfigError):
            command.set_log_file(self.tmp)


    def test_run_interrupt_skips_kill_when_process_finished(self):
        """中断时子进程已结束则不再 kill，异常照常抛出。"""
        process = fake_proc.install(self, exited=True)
        with self.assertRaises(KeyboardInterrupt):
            command.run([sys.executable, "-c", "pass"])
        self.assertFalse(process.killed)

    def test_set_log_file_without_parent_skips_directory_creation(self):
        """父目录为空（文件系统根）时跳过目录创建直接打开日志。"""
        path = os.path.join(self.tmp, "root-log.txt")
        with mock.patch("cxx_tools.common.log.os.path.dirname",
                        return_value=""):
            command.set_log_file(path)
        self.assertTrue(os.path.isfile(path))


class TestSplitArgs(unittest.TestCase):
    """平台感知的参数文本拆分（cmake_args/make_args 的公开约定）。"""

    def test_empty_text_returns_empty_list(self):
        """空文本/纯空白返回空列表。"""
        self.assertEqual([], command.split_args(""))
        self.assertEqual([], command.split_args("   \t  "))

    def test_posix_uses_shell_semantics(self):
        """POSIX：引号内空格保持一个参数，反斜杠按 shell 转义。"""
        with fake_host(False):
            self.assertEqual(
                ["-DFOO=a b", "-DBAR=1"],
                command.split_args('-DFOO="a b" -DBAR=1'))
            self.assertEqual(["/opt/Qt"], command.split_args("/opt/Qt"))

    def test_windows_keeps_backslashes_in_paths(self):
        """Windows：反斜杠路径不被当转义符删掉（本轮修复的回归点）。"""
        with fake_host(True):
            self.assertEqual(
                [r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3\msvc2019_64",
                 "-DFOO=1"],
                command.split_args(
                    r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3\msvc2019_64 "
                    r"-DFOO=1"))
            self.assertNotIn("-DCMAKE_PREFIX_PATH=C:Qt6.12.3msvc2019_64",
                             command.split_args(
                                 r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3"
                                 r"\msvc2019_64"))

    def test_windows_quoted_path_with_spaces(self):
        """Windows：双引号包住含空格路径时引号被去掉、参数保持完整。"""
        with fake_host(True):
            self.assertEqual(
                [r"-DCMAKE_PREFIX_PATH=C:\Program Files\Qt", "-DFOO=1"],
                command.split_args(
                    r'-DCMAKE_PREFIX_PATH="C:\Program Files\Qt" '
                    r"-DFOO=1"))

    def test_windows_separated_define_keeps_backslashes(self):
        """Windows：-D 与值分开写时值里的反斜杠保留。"""
        with fake_host(True):
            self.assertEqual(
                ["-D", r"CMAKE_INSTALL_PREFIX=C:\stage\demo"],
                command.split_args(r"-D CMAKE_INSTALL_PREFIX=C:\stage\demo"))

    def test_windows_trailing_backslashes_and_literal_quote(self):
        """Windows：结尾反斜杠原样保留，反斜杠+引号按字面量引号处理。"""
        with fake_host(True):
            self.assertEqual([r"-DPATH=C:\Qt\\"],
                             command.split_args(r"-DPATH=C:\Qt\\"))
            self.assertEqual([r'-DNAME=C:\Qt\x"'],
                             command.split_args(r'-DNAME=C:\Qt\x\"'))

    def test_make_args_style_tokens(self):
        """make_args 常见形态（VERBOSE=1/-jN）两端都正常拆分。"""
        for windows in (False, True):
            with fake_host(windows):
                self.assertEqual(["VERBOSE=1", "-j4"],
                                 command.split_args("VERBOSE=1 -j4"))

    def test_unbalanced_quote_is_lenient(self):
        """引号不配对时不抛异常，按"尽量拆分"返回（不中断打包）。"""
        with fake_host(False):
            # POSIX 下引号不配对时 shlex 报错，退回空白分词（参数不再合并）。
            self.assertEqual(['-DFOO="a', "b"],
                             command.split_args('-DFOO="a b'))
        with fake_host(True):
            # Windows 拆分不因引号未闭合而失败，空格仍留在同一参数里。
            self.assertEqual(["-DFOO=a b"],
                             command.split_args('-DFOO="a b'))


if __name__ == "__main__":
    unittest.main()
