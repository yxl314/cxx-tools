# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.host`` 的单元测试：宿主平台判定。"""

import os
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.pkg import host


class TestHost(unittest.TestCase):
    """平台判定与解释器所在系统一致。"""

    def test_is_windows_os_name_matches(self):
        """is_windows() 与 os.name 的宿主语义一致。"""
        self.assertEqual(os.name == "nt", host.is_windows())

    def test_is_windows_returns_bool(self):
        """is_windows() 返回布尔值，调用方可直接当条件用。"""
        self.assertIsInstance(host.is_windows(), bool)


if __name__ == "__main__":
    unittest.main()
