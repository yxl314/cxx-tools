# -*- coding: utf-8 -*-
"""编译数据库生成边界（compiledb/bear）最小探针。"""

import os
import shutil
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common.process import run_command
from tests.support.requirements import needs_any_tool


class TestCompiledbProbe(unittest.TestCase):
    """compiledb 或 bear 至少一个能启动；都不存在时 blocked 失败。"""

    @needs_any_tool("compiledb", "bear")
    def test_compiledb_boundary_starts(self):
        tool = shutil.which("compiledb") or shutil.which("bear")
        # compiledb（click 命令行）没有 --version，--help 才能退出 0；
        # bear 支持 --version。只验证边界能启动，不验证工具业务行为。
        if os.path.basename(tool).lower().startswith("compiledb"):
            argv = [tool, "--help"]
        else:
            argv = [tool, "--version"]
        result = run_command(argv)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.output.strip())


if __name__ == "__main__":
    unittest.main()
