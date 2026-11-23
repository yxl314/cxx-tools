# -*- coding: utf-8 -*-
"""最小探针：clang-tidy 外部边界。"""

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


class TestClangTidyProbe(unittest.TestCase):
    """clang-tidy 能启动并返回版本；只验证适配层跑通，不验证业务结果。"""

    @needs_tool("clang-tidy")
    def test_clang_tidy_probe_version_probe_returns_zero(self):
        result = run_command(["clang-tidy", "--version"])
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.output.strip())


if __name__ == "__main__":
    unittest.main()
