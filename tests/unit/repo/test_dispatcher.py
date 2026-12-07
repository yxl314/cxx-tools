# -*- coding: utf-8 -*-
"""``cxx-tools`` 统一入口的用法提示流向。

漏给子命令是用法错误，提示必须写 stderr；``-h/--help`` 是正常请求，写 stdout。
否则 ``cxx-tools > /dev/null`` 会把错误提示一并吞掉，管道/重定向场景无法区分。
"""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from cxx_tools import __main__ as dispatcher
from cxx_tools.common import host


class TestDispatcherStreams(unittest.TestCase):
    """用法提示与错误提示的流归属。"""

    def test_no_arguments_writes_usage_to_stderr(self):
        """无参数：退出码 2，用法写 stderr，stdout 保持干净。"""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dispatcher.main([])
        self.assertEqual(2, code)
        self.assertEqual("", out.getvalue())
        self.assertIn("用法", err.getvalue())

    def test_help_writes_usage_to_stdout(self):
        """``--help``：退出码 0，用法写 stdout，stderr 保持干净。"""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dispatcher.main(["--help"])
        self.assertEqual(0, code)
        self.assertIn("用法", out.getvalue())
        self.assertEqual("", err.getvalue())

    def test_unknown_command_writes_to_stderr(self):
        """未知子命令：退出码 2，错误写 stderr。"""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dispatcher.main(["no-such-command"])
        self.assertEqual(2, code)
        self.assertEqual("", out.getvalue())
        self.assertIn("unknown command", err.getvalue())


class TestDispatcherStdio(unittest.TestCase):
    """R3C-3：Windows 非 UTF-8 控制台/重定向下分发器也要正常输出。

    发器不走四工具共用的 ``common.cli.run_main``，旧实现漏掉
    ``host.configure_stdio()``：``cxx-tools --help`` 在 cp1252 控制台/重定向
    下写中文用法抛 ``UnicodeEncodeError``（rc=1），无参用法退化成 ``\\uXXXX``。
    """

    @staticmethod
    def _cp1252_stream():
        """返回编码为 cp1252、严格报错的文本流及其底层字节缓冲。"""
        buffer = io.BytesIO()
        stream = io.TextIOWrapper(buffer, encoding="cp1252", errors="strict")
        return stream, buffer

    def test_main_configures_stdio_before_any_output(self):
        """所有入口（帮助/版本/无参/未知命令）写输出前都先收口 stdio。"""
        for argv in ([], ["--help"], ["--version"], ["no-such-command"]):
            with self.subTest(argv=argv), \
                    mock.patch.object(dispatcher.host,
                                      "configure_stdio") as configure, \
                    redirect_stdout(io.StringIO()), \
                    redirect_stderr(io.StringIO()):
                dispatcher.main(argv)
            configure.assert_called_once_with()

    def test_help_is_writable_on_non_utf8_console(self):
        """cp1252 重定向下 ``--help`` 不抛 UnicodeEncodeError 且按 UTF-8 写出。"""
        out, buffer = self._cp1252_stream()
        err, _ = self._cp1252_stream()
        with mock.patch.object(host, "is_windows", return_value=True), \
                redirect_stdout(out), redirect_stderr(err):
            code = dispatcher.main(["--help"])
        out.flush()
        self.assertEqual(0, code)
        self.assertIn("用法", buffer.getvalue().decode("utf-8"))

    def test_no_argument_usage_on_non_utf8_console_is_not_escaped(self):
        """cp1252 重定向下无参用法的中文不退化成正字面转义串。"""
        out, _ = self._cp1252_stream()
        err, buffer = self._cp1252_stream()
        with mock.patch.object(host, "is_windows", return_value=True), \
                redirect_stdout(out), redirect_stderr(err):
            code = dispatcher.main([])
        err.flush()
        self.assertEqual(2, code)
        text = buffer.getvalue().decode("utf-8")
        self.assertIn("用法", text)
        self.assertNotIn("\\u7528", text)


if __name__ == "__main__":
    unittest.main()
