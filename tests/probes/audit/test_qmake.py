# -*- coding: utf-8 -*-
"""最小探针：qmake 外部边界。"""

import sys
from pathlib import Path
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common.process import run_command
from tests.support.requirements import needs_tool


class TestQmakeProbe(unittest.TestCase):
    """qmake 能启动并返回版本；只验证适配层跑通，不验证业务结果。"""

    @needs_tool("qmake")
    def test_qmake_probe_version_probe_returns_zero(self):
        result = run_command(["qmake", "--version"])
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.output.strip())


if __name__ == "__main__":
    unittest.main()
