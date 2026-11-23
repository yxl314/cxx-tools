# -*- coding: utf-8 -*-
"""cmake 边界的最小探针：工具存在且能执行 --version。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.requirements import needs_tool
from tests.support.pkg.tool_probe import run_tool


class TestCmakeProbe(unittest.TestCase):
    """不验证 cmake 构建业务，只验证适配层能启动它。"""

    @needs_tool("cmake")
    def test_cmake_version_runs(self):
        """cmake --version 退出 0 且输出非空。"""
        code, output = run_tool(["cmake", "--version"])
        self.assertEqual(0, code, output)
        self.assertNotEqual("", output.strip())


if __name__ == "__main__":
    unittest.main()
