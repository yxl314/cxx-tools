# -*- coding: utf-8 -*-
"""ci_tool/errors 的单元测试。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci import errors


class TestErrors(unittest.TestCase):
    """异常类型是包公开接口。"""

    def test_config_error_is_exception_with_message(self):
        exc = errors.ConfigError("bad config")
        self.assertIsInstance(exc, Exception)
        self.assertEqual(str(exc), "bad config")

    def test_stage_error_is_distinct_type(self):
        self.assertNotEqual(errors.ConfigError, errors.StageError)
        self.assertTrue(issubclass(errors.StageError, Exception))


if __name__ == "__main__":
    unittest.main()
