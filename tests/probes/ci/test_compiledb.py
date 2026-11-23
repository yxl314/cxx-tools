# -*- coding: utf-8 -*-
"""编译数据库生成边界（compiledb/bear）最小探针。"""

import os
import shutil
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.ci.probes import run_probe
from tests.support.requirements import needs_any_tool


class TestCompiledb(unittest.TestCase):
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
        self.assertEqual(run_probe(argv[0], argv[1:]), 0)


if __name__ == "__main__":
    unittest.main()
