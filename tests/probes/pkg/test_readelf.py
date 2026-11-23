# -*- coding: utf-8 -*-
"""readelf 边界的最小探针：工具存在且能执行 --version。"""

import os
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.requirements import needs_tool
from tests.support.pkg.tool_probe import run_tool


class TestReadelfProbe(unittest.TestCase):
    """不验证 ELF 解析业务，只验证工具可启动。"""

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: readelf 用于 POSIX ELF 依赖收集，Windows 走 PE 解析")
    @needs_tool("readelf")
    def test_readelf_version_runs(self):
        """readelf --version 退出 0。"""
        code, output = run_tool(["readelf", "--version"])
        self.assertEqual(0, code, output)
        self.assertNotEqual("", output.strip())


if __name__ == "__main__":
    unittest.main()
