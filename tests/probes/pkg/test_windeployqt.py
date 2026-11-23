# -*- coding: utf-8 -*-
"""windeployqt 边界的最小探针（仅 Windows）。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.platform import windows_only
from tests.support.requirements import needs_tool
from tests.support.pkg.tool_probe import run_tool


@windows_only("windeployqt 只在 Windows 宿主可用")
class TestWindeployqtProbe(unittest.TestCase):
    """不验证部署业务，只验证工具可启动。"""

    @needs_tool("windeployqt")
    def test_windeployqt_help_runs(self):
        """windeployqt --help 能被启动（退出码不作为业务结论）。"""
        code, output = run_tool(["windeployqt", "--help"])
        self.assertIsInstance(code, int)
        self.assertTrue(output is not None)


if __name__ == "__main__":
    unittest.main()
