# -*- coding: utf-8 -*-
"""最小探针：Valgrind 外部边界。"""

import os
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


class TestValgrindProbe(unittest.TestCase):
    """valgrind 能启动并返回版本；只验证适配层跑通，不验证业务结果。"""

    @unittest.skipIf(os.name == "nt", "平台不适用: Valgrind 仅支持 POSIX")
    @needs_tool("valgrind")
    def test_valgrind_probe_version_probe_returns_zero(self):
        result = run_command(["valgrind", "--version"])
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.output.strip())


if __name__ == "__main__":
    unittest.main()
