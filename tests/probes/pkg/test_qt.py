# -*- coding: utf-8 -*-
"""Qt 边界的最小探针：qmake 可查询安装前缀。"""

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


class TestQtProbe(unittest.TestCase):
    """不验证 Qt 部署业务，只验证适配层能定位 Qt 安装。"""

    @needs_tool("qmake")
    def test_qmake_reports_existing_prefix(self):
        """qmake -query QT_INSTALL_PREFIX 返回存在的目录。"""
        code, output = run_tool(["qmake", "-query", "QT_INSTALL_PREFIX"])
        self.assertEqual(0, code, output)
        self.assertTrue(os.path.isdir(output.strip()), output)


if __name__ == "__main__":
    unittest.main()
