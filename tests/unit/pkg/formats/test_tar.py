# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.tar`` 的单元测试：tar.gz 归档内容与命名。"""

import os
import tarfile
import unittest


from tests.support.pkg.formats_case import FormatTestCase
from tests.support.pkg.fake_command import FakeCommandRunner
from tests.support.pkg.fs import ensure_parent, write_text
from tests.support.pkg.platform import make_junction, windows_only

from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.tar import write_tar

class TestTar(FormatTestCase):
    """write_tar 的产物契约。"""

    prefix = "cxx-pkg-tar-"

    def _context(self):
        """构造打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.tmp, self.out,
                              "/opt/demo", ("x86_64", "amd64", "x86_64"),
                              commands=FakeCommandRunner())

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

    @windows_only("junction 是 Windows 重解析点，其它平台没有该语义")
    def test_write_tar_does_not_recurse_into_junction(self):
        """junction 只写自身目录条目、不递归：不重复打包目标内容、不成环。

        标准库 ``tarfile.add`` 把 junction 当普通目录递归：目标内容被重复
        打包、越出 staging 根，junction 指回 staging 祖先时直接无限递归。
        """
        target = os.path.join(self.tmp, "target")
        inside = os.path.join(target, "sub", "inside.txt")
        ensure_parent(inside)
        write_text(inside, "x\n")
        link = os.path.join(self.stage, "jdir")
        if not make_junction(link, target):
            self.skipTest("cannot create a directory junction with mklink /J")
        loop = os.path.join(self.stage, "loop")
        looped = make_junction(loop, self.stage)
        try:
            output = write_tar(self._context())
            with tarfile.open(output, "r:gz") as archive:
                names = archive.getnames()
        finally:
            # junction 必须用 os.rmdir 只删重解析点本身（rmtree 会动目标）。
            for path in (loop, link):
                try:
                    if os.path.isdir(path):
                        os.rmdir(path)
                except OSError:
                    pass
        self.assertIn("jdir", names)
        self.assertFalse([name for name in names if name.startswith("jdir/")])
        if looped:
            self.assertIn("loop", names)
            self.assertFalse([name for name in names
                              if name.startswith("loop/")])

if __name__ == "__main__":
    unittest.main()
