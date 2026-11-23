# -*- coding: utf-8 -*-
"""ctest 外部边界最小探针。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.ci.probes import run_probe
from tests.support.requirements import needs_tool


class TestCtestProbe(unittest.TestCase):
    """ctest 能启动并返回版本；只验证边界跑通，不验证业务结果。"""

    @needs_tool("ctest")
    def test_ctest_version_probe_returns_zero(self):
        self.assertEqual(run_probe("ctest", ["--version"]), 0)


if __name__ == "__main__":
    unittest.main()
