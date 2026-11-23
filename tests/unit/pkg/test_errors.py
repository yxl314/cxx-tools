# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.errors`` 的单元测试：公开异常契约。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.pkg import ConfigError, PackError


class TestErrors(unittest.TestCase):
    """公开异常类型的消息与继承关系。"""

    def test_pack_error_message_is_preserved(self):
        """PackError 的消息原样保留，调用方可直接展示。"""
        error = PackError("failure")
        self.assertEqual("failure", str(error))

    def test_config_error_message_is_preserved(self):
        """ConfigError 的消息原样保留。"""
        error = ConfigError("failure")
        self.assertEqual("failure", str(error))

    def test_config_error_inherits_pack_error(self):
        """ConfigError 是 PackError 子类：一个 except 可捕获全部公开失败。"""
        self.assertTrue(issubclass(ConfigError, PackError))
        with self.assertRaises(PackError):
            raise ConfigError("configuration failure")


if __name__ == "__main__":
    unittest.main()
