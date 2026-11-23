# -*- coding: utf-8 -*-
"""``cxx_tools.audit.errors`` 的单元测试。"""

import sys
from pathlib import Path
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.errors import BuildError, ConfigError


class TestErrors(unittest.TestCase):
    """错误类型体系。"""

    def test_config_error_is_value_error(self):
        self.assertTrue(issubclass(ConfigError, ValueError))

    def test_build_error_is_runtime_error(self):
        self.assertTrue(issubclass(BuildError, RuntimeError))

    def test_config_error_carries_message(self):
        with self.assertRaises(ConfigError) as raised:
            raise ConfigError("bad config")
        self.assertEqual(str(raised.exception), "bad config")


if __name__ == "__main__":
    unittest.main()
