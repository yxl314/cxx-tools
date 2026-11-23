# -*- coding: utf-8 -*-
"""TOML 引号辅助函数的单元测试（测试支撑代码的行为）。"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fs import toml_quote, write_text
from cxx_tools.common.toml import load_file

import unittest


class TestTomlQuote(unittest.TestCase):
    """toml_quote 生成的文本能被解析器原样读回。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-toml-quote-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_toml_quote_escapes_windows_path(self):
        """Windows 路径的反斜杠转义成合法的 TOML 基本字符串。"""
        self.assertEqual('"C:\\\\Users\\\\yxl"',
                         toml_quote("C:\\Users\\yxl"))

    def test_toml_quote_escapes_quotes_and_control_characters(self):
        """双引号与控制字符按 TOML 基本字符串规则转义。"""
        self.assertEqual('"a\\"b\\nc"', toml_quote('a"b\nc'))

    def test_toml_quote_round_trips_windows_path_through_parser(self):
        """转义后的 Windows 路径能被配置解析器原样还原。"""
        windows_path = "C:\\Users\\yxl\\AppData\\Local\\Temp\\cxx-pkg"
        config = write_text(
            os.path.join(self.tmp, "cxx_tools.pkg.toml"),
            '[build]\nsource= %s\n' % toml_quote(windows_path))
        self.assertEqual(windows_path, load_file(config)["build"]["source"])


if __name__ == "__main__":
    unittest.main()
