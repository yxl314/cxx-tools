# -*- coding: utf-8 -*-
"""``cxx_tools.common.log`` 的单元测试：前缀、静默、日志文件与错误类型。"""

import io
import os
import shutil
import sys
import tempfile
import unittest
import contextlib

from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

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


if __name__ == "__main__":
    unittest.main()
