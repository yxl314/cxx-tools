# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.zip`` 的单元测试：布局、时间戳、可复现与权限。"""

import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
import zipfile

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import write_text
from tests.support.pkg.pe import write_pe
from tests.support.pkg.platform import posix_only

from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.zip import write_zip


class TestZip(unittest.TestCase):
    """write_zip 的产物契约。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-zip-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.stage, "data", "models"))
        write_text(os.path.join(self.stage, "app.exe"), "exe-bytes")
        write_text(os.path.join(self.stage, "data", "models", "a.bin"), "bin")
        self.out = os.path.join(self.tmp, "dist")
        os.makedirs(self.out)

    def _context(self, out_dir=None):
        """构造打包上下文。"""
        return PackageContext(
            "zipfixture", "1.2.3", self.stage, self.tmp, out_dir or self.out,
            "", ("win64", "win64", "win64"))

    def test_write_zip_lists_sorted_entries(self):
        """zip 条目按相对路径排序。"""
        output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(["app.exe", "data/models/a.bin"],
                             archive.namelist())

    def test_write_zip_uses_fixed_timestamps(self):
        """条目时间戳固定，保证产物可复现。"""
        output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            for item in archive.infolist():
                self.assertEqual((1980, 1, 1, 0, 0, 0), item.date_time)

    def test_write_zip_is_reproducible(self):
        """同样输入两次生成完全相同的字节。"""
        first = os.path.join(self.tmp, "dist1")
        second = os.path.join(self.tmp, "dist2")
        os.makedirs(first)
        os.makedirs(second)
        path1 = write_zip(self._context(first))
        path2 = write_zip(self._context(second))
        with open(path1, "rb") as left, open(path2, "rb") as right:
            self.assertEqual(left.read(), right.read())

    @posix_only("权限位来自 POSIX stat")
    def test_write_zip_preserves_posix_mode(self):
        """POSIX 上 zip external_attr 记录源文件权限位。"""
        path = os.path.join(self.stage, "data", "models", "a.bin")
        os.chmod(path, 0o600)
        output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            mode = archive.getinfo("data/models/a.bin").external_attr >> 16
        self.assertEqual(0o600, mode & 0o777)

    def test_write_zip_windows_modes_are_deterministic(self):
        """Windows 上按扩展名固定 0755/0644，不受只读属性影响。"""
        write_pe(os.path.join(self.stage, "tool.exe"), [])
        write_text(os.path.join(self.stage, "Qt6Core.dll"), "dll\n")
        with fake_host(True):
            output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            modes = dict((info.filename, (info.external_attr >> 16) & 0o777)
                         for info in archive.infolist())
        self.assertEqual(0o755, modes["app.exe"])
        self.assertEqual(0o755, modes["tool.exe"])
        self.assertEqual(0o644, modes["Qt6Core.dll"])
        self.assertEqual(0o644, modes["data/models/a.bin"])

    @posix_only("符号链接需要 POSIX 语义（Windows 创建链接需管理员权限）")
    def test_write_zip_preserves_symbolic_links(self):
        """zip 保留文件/目录/断链符号链接（与 tar 一致），不崩溃、不丢条目。"""
        os.makedirs(os.path.join(self.stage, "real"))
        write_text(os.path.join(self.stage, "real", "plain.txt"), "x")
        os.symlink("plain.txt", os.path.join(self.stage, "real", "link.txt"))
        os.symlink("real", os.path.join(self.stage, "dirlink"))
        os.symlink("/definitely/missing", os.path.join(self.stage, "broken"))
        output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            names = archive.namelist()
            self.assertIn("real/link.txt", names)
            self.assertIn("dirlink", names)
            self.assertIn("broken", names)
            for name, target in (("real/link.txt", "plain.txt"),
                                 ("dirlink", "real"),
                                 ("broken", "/definitely/missing")):
                info = archive.getinfo(name)
                self.assertEqual(
                    stat.S_IFLNK, (info.external_attr >> 16) & 0o170000)
                self.assertEqual(target.encode("utf-8"), archive.read(name))

    def test_write_zip_name_uses_tar_arch_slot(self):
        """包名使用 arch 元组的 tar 槽位（win64）。"""
        output = write_zip(self._context())
        self.assertEqual("zipfixture-1.2.3-win64.zip",
                         os.path.basename(output))


if __name__ == "__main__":
    unittest.main()
