# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.support.run`` 的单元测试：PackError 收敛与输出编排。"""

import os
import shutil
import sys
import tempfile
import unittest


from tests.support.pkg import fake_proc

from cxx_tools.common.log import close_log_file, set_quiet
from cxx_tools.pkg.errors import PackError
from cxx_tools.pkg.support.run import CommandPort


class TestRun(unittest.TestCase):
    """CommandPort.run() 的返回/异常契约。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-run-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.port = CommandPort()
        set_quiet(False)
        self.addCleanup(set_quiet, False)
        close_log_file()
        self.addCleanup(close_log_file)

    def test_run_returns_output_and_returncode(self):
        """self.port.run() 返回 (0, 输出文本)。"""
        code, output = self.port.run(
            [sys.executable, "-c", "print('hello')"], cwd=self.tmp)
        self.assertEqual(0, code)
        self.assertIn("hello", output)

    def test_run_nonzero_without_check_returns_code(self):
        """check = False 时非零返回码原样返回，不抛异常。"""
        code, _output = self.port.run(
            [sys.executable, "-c", "raise SystemExit(3)"],
            cwd=self.tmp, check=False)
        self.assertEqual(3, code)

    def test_run_nonzero_with_check_raises_pack_error(self):
        """check = True 时非零返回码收敛为 PackError。"""
        with self.assertRaises(PackError):
            self.port.run([sys.executable, "-c", "raise SystemExit(3)"], cwd=self.tmp)

    def test_run_missing_executable_raises_pack_error(self):
        """无法启动的命令收敛为 PackError，而不是裸 OSError。"""
        with self.assertRaises(PackError):
            self.port.run([os.path.join(self.tmp, "definitely-missing")], cwd=self.tmp)

    def test_run_nul_argument_raises_pack_error(self):
        """argv 含 NUL（subprocess 抛 ValueError）同样收敛为 PackError。"""
        with self.assertRaises(PackError):
            self.port.run([sys.executable + "\0"], cwd=self.tmp)

    def test_run_decodes_non_utf8_output_with_replacement(self):
        """非 UTF-8 输出按 UTF-8 宽容解码，不抛解码异常。"""
        code, output = self.port.run(
            [sys.executable, "-c",
             "import sys; sys.stdout.buffer.write(b'\\xff\\n')"],
            cwd=self.tmp)
        self.assertEqual(0, code)
        self.assertIn("\ufffd", output)

    def test_run_interrupt_kills_child_process(self):
        """等待输出被中断时杀掉子进程并把异常继续抛出。"""
        process = fake_proc.install(self)
        with self.assertRaises(KeyboardInterrupt):
            self.port.run([sys.executable, "-c", "pass"])
        self.assertTrue(process.killed)

    def test_run_merges_extra_environment(self):
        """env 覆盖项合并进子进程环境。"""
        _code, output = self.port.run(
            [sys.executable, "-c",
             "import os; print(os.environ.get('CXX_PKG_TEST_ENV', ''))"],
            env={"CXX_PKG_TEST_ENV": "yes"})
        self.assertIn("yes", output)

    def test_run_quiet_mode_still_returns_output(self):
        """静默模式不打印命令但照常返回输出。"""
        set_quiet(True)
        _code, output = self.port.run([sys.executable, "-c", "print('quiet-output')"])
        self.assertIn("quiet-output", output)

    def test_run_output_without_trailing_newline_is_returned(self):
        """输出末尾没有换行时仍按原文返回。"""
        _code, output = self.port.run(
            [sys.executable, "-c",
             "import sys; sys.stdout.write('no-newline')"])
        self.assertEqual("no-newline", output)

    def test_run_skips_blank_lines_when_echoing(self):
        """回显时忽略只含空白的行，正常行照常返回。"""
        _code, output = self.port.run(
            [sys.executable, "-c",
             "import sys; sys.stdout.write('   \\nhello\\n')"])
        self.assertIn("hello", output)

    def test_run_interrupt_skips_kill_when_process_finished(self):
        """中断时子进程已结束则不再 kill，异常照常抛出。"""
        process = fake_proc.install(self, exited=True)
        with self.assertRaises(KeyboardInterrupt):
            self.port.run([sys.executable, "-c", "pass"])
        self.assertFalse(process.killed)


if __name__ == "__main__":
    unittest.main()
