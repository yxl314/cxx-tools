# -*- coding: utf-8 -*-
"""``cxx-tools`` 统一入口的用法提示流向。

漏给子命令是用法错误，提示必须写 stderr；``-h/--help`` 是正常请求，写 stdout。
否则 ``cxx-tools > /dev/null`` 会把错误提示一并吞掉，管道/重定向场景无法区分。
"""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

from cxx_tools import __main__ as dispatcher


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


if __name__ == "__main__":
    unittest.main()
