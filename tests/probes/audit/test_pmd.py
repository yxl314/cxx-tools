# -*- coding: utf-8 -*-
"""最小探针：PMD 外部边界。"""

import sys
from pathlib import Path
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

import shutil

from cxx_tools.common.process import run_command
from tests.support.requirements import needs_tool


class TestPmdProbe(unittest.TestCase):
    """pmd 能启动并返回版本；只验证适配层跑通，不验证业务结果。"""

    @needs_tool("pmd")
    def test_pmd_probe_version_probe_returns_zero(self):
        # Windows 上 pmd 是 .bat 启动器，必须用 which 解析出的完整路径，
        # 否则 list 形式的 CreateProcess 不会按 PATHEXT 找到它。
        pmd = shutil.which("pmd")
        result = run_command([pmd, "--version"])
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.output.strip())


if __name__ == "__main__":
    unittest.main()
