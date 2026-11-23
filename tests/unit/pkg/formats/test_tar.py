# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.tar`` 的单元测试：tar.gz 归档内容与命名。"""

import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fs import write_text

from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.tar import write_tar


class TestTar(unittest.TestCase):
    """write_tar 的产物契约。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-tar-")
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

    def test_write_tar_creates_archive_with_stage_files(self):
        """归档包含 staging 的相对路径。"""
        output = write_tar(self._context())
        self.assertTrue(os.path.isfile(output))
        with tarfile.open(output, "r:gz") as archive:
            self.assertIn("opt/demo/app", archive.getnames())

    def test_write_tar_name_uses_tar_arch_slot(self):
        """包名使用 arch 元组的 tar 槽位。"""
        output = write_tar(self._context())
        self.assertEqual("demo-1.0.0-x86_64.tar.gz",
                         os.path.basename(output))


if __name__ == "__main__":
    unittest.main()
