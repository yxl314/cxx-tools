# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.zip`` 的单元测试：布局、时间戳、可复现与权限。"""

import os
import shutil
import stat
import tempfile
import tracemalloc
import unittest
import zipfile


from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import ensure_parent, write_text
from tests.support.pkg.pe import write_pe
from tests.support.pkg.platform import (make_junction, posix_only,
                                        requires_symlinks, windows_only)

from tests.support.pkg.fake_command import FakeCommandRunner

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
            "", ("win64", "win64", "win64"),
            commands=FakeCommandRunner())

    def test_write_zip_lists_sorted_entries(self):
        """zip 条目（含目录）按相对路径排序。"""
        output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(["app.exe", "data/", "data/models/",
                              "data/models/a.bin"], archive.namelist())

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

    def test_write_zip_marks_regular_files_as_s_ifreg(self):
        """P-K6：普通文件条目 external_attr 高 16 位必须含 S_IFREG。

        只写权限位时 Info-ZIP ``zipinfo`` 把类型列显示成 ``?``（未知类型）；
        目录/符号链接条目已分别写 S_IFDIR/S_IFLNK，文件条目要一致。
        """
        output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            for info in archive.infolist():
                mode = info.external_attr >> 16
                if info.filename.endswith("/"):
                    self.assertEqual(stat.S_IFDIR, mode & 0o170000,
                                     info.filename)
                else:
                    self.assertEqual(stat.S_IFREG, mode & 0o170000,
                                     info.filename)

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
        # 目录权限与 POSIX 下的 tar 条目一致：Windows 上固定 0755。
        self.assertEqual(0o755, modes["data/"])
        self.assertEqual(0o755, modes["data/models/"])

    @posix_only("符号链接需要 POSIX 语义（Windows 创建链接需管理员权限）")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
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

    @windows_only("junction 是 Windows 重解析点，其它平台没有该语义")
    def test_write_zip_does_not_recurse_into_junction(self):
        """junction 只写目录条目、不递归：不重复打包目标内容、不成环。

        旧实现只看 ``os.path.isdir``（junction 在 ``os.path.islink`` 看来不是
        链接），会把 junction 当普通目录走进去：目标内容被重复打包、越出
        staging 根，junction 指回 staging 祖先时直接无限递归。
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
            output = write_zip(self._context())
            with zipfile.ZipFile(output) as archive:
                names = archive.namelist()
        finally:
            # junction 必须用 os.rmdir 只删重解析点本身（rmtree 会动目标）。
            for path in (loop, link):
                try:
                    if os.path.isdir(path):
                        os.rmdir(path)
                except OSError:
                    pass
        self.assertIn("jdir/", names)
        self.assertNotIn("jdir/sub/", names)
        self.assertNotIn("jdir/sub/inside.txt", names)
        if looped:
            self.assertIn("loop/", names)
            self.assertNotIn("loop/data/", names)

    @posix_only("目录权限位来自 POSIX stat")
    def test_write_zip_keeps_empty_directories(self):
        """空目录（以及嵌套空目录）在 zip 里有显式目录条目，解压后保留。"""
        empty = os.path.join(self.stage, "extras", "keepdir")
        os.makedirs(empty)
        os.chmod(empty, 0o750)
        output = write_zip(self._context())
        with zipfile.ZipFile(output) as archive:
            names = archive.namelist()
            self.assertIn("extras/", names)
            self.assertIn("extras/keepdir/", names)
            info = archive.getinfo("extras/keepdir/")
            mode = info.external_attr >> 16
            self.assertEqual(stat.S_IFDIR, mode & 0o170000)
            self.assertEqual(0o750, mode & 0o777)
            # 低 16 位是 DOS 目录属性：只设 Unix 权限位时部分解压器不建目录。
            self.assertTrue(info.external_attr & 0x10)
            self.assertEqual(b"", archive.read("extras/keepdir/"))

    def _stage_with_payload(self, name, size):
        """建一个只含 ``size`` 字节大文件的 staging，返回其根目录。"""
        root = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(root, "data"))
        with open(os.path.join(root, "data", "big.bin"), "wb") as stream:
            chunk = b"\0" * min(size, 1024 * 1024)
            left = size
            while left > 0:
                take = min(left, len(chunk))
                stream.write(chunk[:take])
                left -= take
        return root

    def _zip_peak(self, stage_root, name):
        """写一次 zip 并返回 tracemalloc 记录的峰值字节数。"""
        out = os.path.join(self.tmp, name)
        os.makedirs(out)
        context = PackageContext(
            "zipfixture", "1.2.3", stage_root, self.tmp, out,
            "", ("win64", "win64", "win64"),
            commands=FakeCommandRunner())
        tracemalloc.start()
        try:
            write_zip(context)
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        return peak

    def test_write_zip_streams_file_content(self):
        """文件内容流式写入：峰值内存不随文件大小线性增长。

        用差分而不是绝对阈值：不同平台/解释器基线不同（Windows 上
        ``shutil.COPY_BUFSIZE`` 是 1 MiB，且常量开销更高），绝对阈值会误杀
        流式实现。真正要保证的是"8 MiB 与 256 KiB 的峰值差远小于文件大小
        差"——整块读取时差值约等于文件大小差（7.75 MiB），流式时只差一个
        固定缓冲区。
        """
        small = self._stage_with_payload("stage-small", 256 * 1024)
        large = self._stage_with_payload("stage-large", 8 * 1024 * 1024)
        small_peak = self._zip_peak(small, "dist-small")
        large_peak = self._zip_peak(large, "dist-large")
        # 整块读取时 large 会比 small 多分配约 7.75 MiB。
        self.assertLess(large_peak - small_peak, 2 * 1024 * 1024,
                        "peak grew with file size: small=%d large=%d"
                        % (small_peak, large_peak))


if __name__ == "__main__":
    unittest.main()
