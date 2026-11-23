# -*- coding: utf-8 -*-
"""standardize_tool/errors 的单元测试。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.standardize import errors


class TestErrors(unittest.TestCase):
    """异常类型属于包公开接口。"""

    def test_standardize_error_is_exception_with_message(self):
        exc = errors.StandardizeError("bad config")
        self.assertIsInstance(exc, Exception)
        self.assertEqual(str(exc), "bad config")


if __name__ == "__main__":
    unittest.main()
