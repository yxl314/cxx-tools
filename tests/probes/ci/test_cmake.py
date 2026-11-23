# -*- coding: utf-8 -*-
"""cmake 最小探针：只验证工具能启动，不验证其业务结果。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.ci.probes import run_probe
from tests.support.requirements import needs_tool


class TestCMake(unittest.TestCase):
    """外部边界可用性探针（工具缺失时 blocked 失败，不 skip）。"""

    @needs_tool("cmake")
    def test_boundary_start_returns_zero(self):
        self.assertEqual(run_probe("cmake", ["--version"]), 0)


if __name__ == "__main__":
    unittest.main()
