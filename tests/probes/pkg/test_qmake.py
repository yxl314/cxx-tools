# -*- coding: utf-8 -*-
"""qmake 边界的最小探针：工具存在且能执行 -query。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.requirements import needs_tool
from tests.support.pkg.tool_probe import run_tool


class TestQmakeProbe(unittest.TestCase):
    """不验证 qmake 构建业务，只验证能查询 Qt 安装信息。"""

    @needs_tool("qmake")
    def test_qmake_query_version_runs(self):
        """qmake -query QT_VERSION 退出 0 且输出版本号。"""
        code, output = run_tool(["qmake", "-query", "QT_VERSION"])
        self.assertEqual(0, code, output)
        self.assertNotEqual("", output.strip())


if __name__ == "__main__":
    unittest.main()
