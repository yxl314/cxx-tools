# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.run`` 的单元测试：自解压脚本结构。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fs import write_text

from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.run import write_run


class TestRun(unittest.TestCase):
    """write_run 生成的脚本头与载荷。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-run-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.stage, "opt", "demo"))
        write_text(os.path.join(self.stage, "opt", "demo", "app"), "app\n")
        self.out = os.path.join(self.tmp, "dist")
        os.makedirs(self.out)

    def _context(self):
        """构造打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.tmp, self.out,
                              "/opt/demo", ("x86_64", "amd64", "x86_64"))

    def test_write_run_creates_executable_installer(self):
        """生成的文件可执行且以 shell 头开始。"""
        output = write_run(self._context())
        self.assertTrue(os.access(output, os.X_OK))
        with open(output, "rb") as stream:
            header = stream.read(512)
        self.assertTrue(header.startswith(b"#!/bin/sh\n"))
        self.assertIn(b"DESTDIR", header)

    def test_write_run_embeds_payload_marker(self):
        """脚本头与 tar 载荷之间有分隔标记，安装脚本据此定位载荷。"""
        output = write_run(self._context())
        with open(output, "rb") as stream:
            content = stream.read()
        self.assertIn(b"__CXX_PKG_PAYLOAD__\n", content)
        self.assertGreater(len(content), len(b"__CXX_PKG_PAYLOAD__\n"))

    def test_write_run_name_uses_tar_arch_slot(self):
        """包名使用 arch 元组的 tar 槽位。"""
        output = write_run(self._context())
        self.assertEqual("demo-1.0.0-x86_64.run",
                         os.path.basename(output))


if __name__ == "__main__":
    unittest.main()
