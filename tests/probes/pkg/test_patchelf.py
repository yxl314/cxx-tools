# -*- coding: utf-8 -*-
"""patchelf 边界的最小探针：工具存在且能执行 --version。"""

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


class TestPatchelfProbe(unittest.TestCase):
    """不验证 RPATH 重写业务，只验证工具可启动。"""

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: patchelf 是 POSIX 打包工具，Windows 产物不走该格式")
    @needs_tool("patchelf")
    def test_patchelf_version_runs(self):
        """patchelf --version 退出 0。"""
        code, output = run_tool(["patchelf", "--version"])
        self.assertEqual(0, code, output)
        self.assertNotEqual("", output.strip())


if __name__ == "__main__":
    unittest.main()
