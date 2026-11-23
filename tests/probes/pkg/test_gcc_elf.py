# -*- coding: utf-8 -*-
"""gcc/readelf 边界的最小探针：真实编译产物能被 ELF 解析器识别。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.platform import posix_only
from tests.support.requirements import needs_tool
from tests.support.pkg.tool_probe import run_tool

from cxx_tools.pkg.deps.elf import has_dynamic_section, is_elf


@posix_only("gcc/POSIX 路径语义")
class TestGccElfProbe(unittest.TestCase):
    """真实工具产物与解析适配器的最小衔接验证。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-elf-probe-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.source = os.path.join(self.tmp, "main.c")
        with open(self.source, "w", encoding="utf-8") as stream:
            stream.write("int main(void) { return 0; }\n")

    @needs_tool("gcc")
    def test_static_binary_has_no_dynamic_section(self):
        """gcc -static 产物没有动态段。"""
        binary = os.path.join(self.tmp, "static")
        code, output = run_tool(
            ["gcc", "-static", "-o", binary, self.source])
        self.assertEqual(0, code, output)
        self.assertTrue(is_elf(binary))
        self.assertFalse(has_dynamic_section(binary))

    @needs_tool("gcc")
    def test_dynamic_binary_has_dynamic_section(self):
        """默认动态链接产物有动态段。"""
        binary = os.path.join(self.tmp, "dynamic")
        code, output = run_tool(["gcc", "-o", binary, self.source])
        self.assertEqual(0, code, output)
        self.assertTrue(has_dynamic_section(binary))


if __name__ == "__main__":
    unittest.main()
