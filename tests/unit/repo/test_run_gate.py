# -*- coding: utf-8 -*-
"""tests/run.py 的 BLOCKED 分类与退出码契约。"""

import importlib.util
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock


def _load_runner():
    """按路径加载 tests/run.py（它不是包模块）。"""
    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), "run.py")
    spec = importlib.util.spec_from_file_location("tests_run", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestRunGate(unittest.TestCase):
    """BLOCKED 不能记成通过，也不能和真实失败混在一起。"""

    def setUp(self):
        self.runner = _load_runner()

    def test_classify_separates_blocked_from_real_failures(self):
        """traceback 里带 BLOCKED: 的 failure 单独计数。"""
        failures = [("a", "Traceback ...\nAssertionError: BLOCKED: no tool"),
                    ("b", "Traceback ...\nAssertionError: real bug")]
        self.assertEqual((1, 1), self.runner.classify_failures(failures))

    def _main(self, failures, errors=(), skipped=()):
        result = mock.Mock()
        result.testsRun = len(failures) + len(errors) + len(skipped)
        result.failures = list(failures)
        result.errors = list(errors)
        result.skipped = list(skipped)
        out = io.StringIO()
        with mock.patch.object(self.runner.unittest.TestLoader, "discover",
                               return_value=()):
            with mock.patch.object(self.runner.unittest.TextTestRunner, "run",
                                   return_value=result):
                with redirect_stdout(out):
                    code = self.runner.main()
        return code, out.getvalue()

    def test_blocked_only_returns_three(self):
        """仅 blocked 时返回 3，并在结果行打印 blocked=N。"""
        code, out = self._main([("a", "AssertionError: BLOCKED: no tool")])
        self.assertEqual(3, code)
        self.assertIn("blocked=1", out)

    def test_real_failure_takes_precedence_over_blocked(self):
        """真实失败优先返回 1，同时仍统计 blocked。"""
        code, out = self._main(
            [("a", "AssertionError: BLOCKED: no tool"),
             ("b", "AssertionError: real bug")])
        self.assertEqual(1, code)
        self.assertIn("failures=1", out)
        self.assertIn("blocked=1", out)


if __name__ == "__main__":
    unittest.main()
