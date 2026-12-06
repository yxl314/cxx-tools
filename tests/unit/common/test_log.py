# -*- coding: utf-8 -*-
"""``cxx_tools.common.log`` 的单元测试：前缀、静默、日志文件与错误类型。"""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import contextlib
from pathlib import Path
from unittest import mock



from cxx_tools.common import log as log_module
from cxx_tools.common.errors import ConfigError
from cxx_tools.common.log import (close_log_file, configure, emit, log,
                                  set_log_file, set_quiet, warn)


class TestLog(unittest.TestCase):
    """log/warn/emit 与 --quiet/--log-file 的契约。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-log-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        configure("[cxx-test]")
        self.addCleanup(configure, "")
        set_quiet(False)
        self.addCleanup(set_quiet, False)
        close_log_file()
        self.addCleanup(close_log_file)

    def test_log_writes_to_stdout(self):
        """log 在非静默时写标准输出。"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            log("hello")
        self.assertIn("hello", out.getvalue())

    def test_quiet_suppresses_log_output(self):
        """set_quiet(True) 后普通日志不再写标准输出。"""
        set_quiet(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            log("hello")
        self.assertEqual("", out.getvalue())

    def test_warn_writes_to_stderr(self):
        """warn 写标准错误，不受 quiet 影响。"""
        set_quiet(True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            warn("careful")
        self.assertIn("careful", err.getvalue())

    def test_emit_writes_stdout_even_when_quiet(self):
        """emit 输出结果行，不受 quiet 抑制。"""
        set_quiet(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            emit("result\n")
        self.assertIn("result", out.getvalue())

    def test_log_file_captures_messages(self):
        """--log-file 打开的日志文件包含完整输出。"""
        path = os.path.join(self.tmp, "tool.log")
        set_log_file(path)
        set_quiet(True)
        log("hello")
        close_log_file()
        with open(path, "r", encoding="utf-8") as stream:
            self.assertIn("hello", stream.read())

    def test_invalid_log_directory_raises_config_error(self):
        """日志目录无法创建时是配置错误。"""
        blocker = os.path.join(self.tmp, "blocked")
        with open(blocker, "w", encoding="utf-8") as stream:
            stream.write("x")
        with self.assertRaises(ConfigError):
            set_log_file(os.path.join(blocker, "tool.log"))

    def test_log_file_directory_path_raises_config_error(self):
        """日志路径是目录时收敛为 ConfigError。"""
        with self.assertRaises(ConfigError):
            set_log_file(self.tmp)

    def test_write_failure_warns_and_disables_file_logging(self):
        """日志文件写失败（磁盘满等）不能抛异常，只告警并停止写文件。"""
        class BrokenStream:
            def __init__(self):
                self.closed = False

            def write(self, text):
                raise OSError("disk full")

            def flush(self):
                raise OSError("disk full")

            def close(self):
                self.closed = True

        broken = BrokenStream()
        err = io.StringIO()
        with mock.patch.object(log_module, "_LOG_STREAM", broken), \
                contextlib.redirect_stderr(err):
            log("hello")
        self.assertIn("cannot write log file", err.getvalue())
        self.assertIn("disk full", err.getvalue())
        self.assertTrue(broken.closed)
        self.assertIsNone(log_module._LOG_STREAM)

    def test_close_failure_is_reported_but_not_raised(self):
        """close 刷盘失败时只告警，不把异常抛给退出码路径。"""
        class BrokenClose:
            def write(self, text):
                pass

            def flush(self):
                pass

            def close(self):
                raise OSError("flush failed")

        err = io.StringIO()
        with mock.patch.object(log_module, "_LOG_STREAM", BrokenClose()), \
                contextlib.redirect_stderr(err):
            close_log_file()
        self.assertIn("cannot close log file", err.getvalue())
        self.assertIsNone(log_module._LOG_STREAM)


class TestBrokenPipe(unittest.TestCase):
    """下游管道提前关闭（``| head``、``| grep -q``）时输出层必须容忍。"""

    def setUp(self):
        configure("[cxx-test]")
        self.addCleanup(configure, "")
        set_quiet(False)

    @staticmethod
    def _broken_stream():
        """构造写/flush 都抛 BrokenPipeError 的文本流。"""
        class BrokenStream:
            def write(self, text):
                raise BrokenPipeError(32, "Broken pipe")

            def flush(self):
                raise BrokenPipeError(32, "Broken pipe")

        return BrokenStream()

    def test_log_tolerates_broken_pipe(self):
        """log 的 write 与 flush 都抛 BrokenPipeError 时不能向上传播。"""
        with mock.patch.object(log_module.sys, "stdout",
                               self._broken_stream()):
            log("hello")
            warn("careful")

    def test_emit_tolerates_broken_pipe(self):
        """emit 的结果行写到断开的 stdout 时同样静默。"""
        with mock.patch.object(log_module.sys, "stdout",
                               self._broken_stream()):
            emit("result\n")

    def test_write_stream_tolerates_broken_pipe(self):
        """write_stream 直接面对断开的流也不抛（纯函数层回归）。"""
        log_module.write_stream(self._broken_stream(), "text")

    @unittest.skipIf(os.name == "nt", "POSIX 管道语义")
    def test_pipeline_with_closed_stdout_exits_cleanly(self):
        """真实管道：``| head`` 式提前关闭后子进程返回 0 且无 traceback。"""
        root = Path(__file__).resolve().parents[3]
        code = (
            "import sys, time\n"
            "sys.path.insert(0, {root!r})\n"
            "from cxx_tools.common import log\n"
            "log.configure('[cxx-test]')\n"
            "log.log('line 0')\n"
            "time.sleep(0.3)\n"
            "for index in range(2000):\n"
            "    log.log('line %d' % index)\n"
        ).format(root=str(root / "src"))
        process = subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process.stdout.readline()
        process.stdout.close()
        _out, err = process.communicate()
        self.assertEqual(0, process.returncode)
        self.assertNotIn(b"Traceback", err)
        self.assertNotIn(b"BrokenPipeError", err)


if __name__ == "__main__":
    unittest.main()
