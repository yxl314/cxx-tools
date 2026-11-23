# -*- coding: utf-8 -*-
"""``cxx_tools.audit.types`` 的单元测试。"""

import sys
from pathlib import Path
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.types import CheckResult, is_failure, result_label


def _result(**overrides):
    """构造默认通过的检查结果。"""
    values = {"name": "compat", "report": Path("/tmp/report.txt"),
              "ok": True, "summary": "ok"}
    values.update(overrides)
    return CheckResult(**values)


class TestTypes(unittest.TestCase):
    """CheckResult 判定函数。"""

    def test_check_result_defaults_are_not_skipped(self):
        entry = _result()
        self.assertFalse(entry.skipped)
        self.assertEqual(entry.skip_reason, "")
        self.assertEqual(entry.details, "")

    def test_result_label_passed_returns_ok(self):
        self.assertEqual(result_label(_result()), "OK")

    def test_result_label_failed_returns_fail(self):
        self.assertEqual(result_label(_result(ok=False)), "FAIL")

    def test_result_label_skipped_returns_skipped(self):
        self.assertEqual(
            result_label(_result(ok=False, skipped=True)), "SKIPPED")

    def test_is_failure_failed_returns_true(self):
        self.assertTrue(is_failure(_result(ok=False)))

    def test_is_failure_skipped_returns_false(self):
        self.assertFalse(is_failure(_result(ok=False, skipped=True)))

    def test_is_failure_passed_returns_false(self):
        self.assertFalse(is_failure(_result()))


if __name__ == "__main__":
    unittest.main()
