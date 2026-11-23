# -*- coding: utf-8 -*-
"""``cxx_tools.common.fs`` 的单元测试：复制/删除/可执行文件扫描与符号链接策略。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import ensure_parent, write_text
from tests.support.pkg.pe import write_pe
from tests.support.pkg.platform import posix_only

from cxx_tools.common import fs


class TestFs(unittest.TestCase):
    """文件系统工具的公开函数。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-fs-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


    def test_ensure_dir_creates_nested_directories(self):
        """ensure_dir 递归创建不存在目录。"""
        target = os.path.join(self.tmp, "a", "b", "c")
        fs.ensure_dir(target)
        self.assertTrue(os.path.isdir(target))

    def test_ensure_dir_on_existing_directory_is_noop(self):
        """已存在目录不报错。"""
        fs.ensure_dir(self.tmp)

    def test_copy_file_copies_regular_file(self):
        """常规文件按内容复制，必要时创建父目录。"""
        source = write_text(os.path.join(self.tmp, "source.txt"), "payload\n")
        destination = os.path.join(self.tmp, "nested", "dest.txt")
        fs.copy_file(source, destination)
        with open(destination, "r", encoding="utf-8") as stream:
            self.assertEqual("payload\n", stream.read())

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_keeps_resolvable_relative_symlink(self):
        """搬到新位置仍能解开的相对链接保留为链接。"""
        target = write_text(os.path.join(self.tmp, "real.so.1"), "lib")
        link = os.path.join(self.tmp, "real.so")
        os.symlink("real.so.1", link)
        stage = os.path.join(self.tmp, "stage")
        os.makedirs(stage)
        shutil.copy2(target, os.path.join(stage, "real.so.1"))
        destination = os.path.join(stage, "real.so")
        fs.copy_file(link, destination)
        self.assertTrue(os.path.islink(destination))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_dereferences_absolute_symlink(self):
        """绝对链接只指向构建机路径，复制实体而不是链接。"""
        target = write_text(os.path.join(self.tmp, "real.txt"), "payload\n")
        link = os.path.join(self.tmp, "link.txt")
        os.symlink(target, link)
        destination = os.path.join(self.tmp, "stage", "link.txt")
        fs.copy_file(link, destination)
        self.assertFalse(os.path.islink(destination))
        self.assertTrue(os.path.isfile(destination))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_falls_back_when_symlink_denied(self):
        """创建链接失败时退化为复制实体（Windows 无权限场景）。"""
        source = write_text(os.path.join(self.tmp, "stage-src.txt"), "x")
        destination = os.path.join(self.tmp, "dest.txt")
        original = fs.os.symlink

        def denied(_target, _path):
            raise OSError(1, "symlink privilege not held")

        fs.os.symlink = denied
        self.addCleanup(setattr, fs.os, "symlink", original)
        fs.copy_file(source, destination)
        self.assertTrue(os.path.isfile(destination))

    def test_copy_tree_copies_nested_tree(self):
        """目录树按结构复制。"""
        source = os.path.join(self.tmp, "tree")
        ensure_parent(os.path.join(source, "sub", "file.txt"))
        write_text(os.path.join(source, "sub", "file.txt"), "x")
        destination = os.path.join(self.tmp, "out")
        fs.copy_tree(source, destination)
        self.assertTrue(os.path.isfile(
            os.path.join(destination, "sub", "file.txt")))

    def test_remove_tree_removes_directory_and_file(self):
        """remove_tree 同时处理目录树与单文件，缺失时忽略。"""
        directory = os.path.join(self.tmp, "dir")
        ensure_parent(os.path.join(directory, "file.txt"))
        write_text(os.path.join(directory, "file.txt"), "x")
        fs.remove_tree(directory)
        self.assertFalse(os.path.exists(directory))
        single = write_text(os.path.join(self.tmp, "single.txt"), "x")
        fs.remove_tree(single)
        self.assertFalse(os.path.exists(single))
        fs.remove_tree(single)

    @posix_only("可执行位是 POSIX 语义")
    def test_find_executables_returns_executable_files(self):
        """按可执行位查找可执行文件，排除库与中间产物。"""
        app = os.path.join(self.tmp, "app")
        write_text(app, "#!/bin/sh\n")
        os.chmod(app, 0o755)
        write_text(os.path.join(self.tmp, "libfoo.so"), "x")
        self.assertEqual([app], fs.find_executables(self.tmp))

    def test_find_executables_filters_exe_on_windows(self):
        """Windows 上按 .exe 扩展名判定可执行文件。"""
        write_pe(os.path.join(self.tmp, "app.exe"), [])
        write_text(os.path.join(self.tmp, "readme.txt"), "x")
        with fake_host(True):
            found = fs.find_executables(self.tmp)
        self.assertEqual([os.path.join(self.tmp, "app.exe")], found)


    def test_ensure_dir_empty_path_is_noop(self):
        """空路径表示无操作，不创建也不报错。"""
        fs.ensure_dir("")

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_drops_unresolvable_relative_symlink(self):
        """相对链接的目标不在目标目录时复制实体内容。"""
        source_dir = os.path.join(self.tmp, "src")
        fs.ensure_dir(source_dir)
        fs.ensure_dir(source_dir)
        write_text(os.path.join(source_dir, "lib.so.1"), "library\n")
        link = os.path.join(source_dir, "lib.so")
        os.symlink("lib.so.1", link)
        destination = os.path.join(self.tmp, "dest", "lib.so")
        fs.copy_file(link, destination)
        self.assertFalse(os.path.islink(destination))
        with open(destination, "r", encoding="utf-8") as stream:
            self.assertEqual("library\n", stream.read())

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_replaces_existing_destination_with_link(self):
        """目标已存在且链接可在新位置解开时，先删除再重建链接。"""
        destination_dir = os.path.join(self.tmp, "dest")
        fs.ensure_dir(destination_dir)
        write_text(os.path.join(destination_dir, "lib.so.1"), "library\n")
        source_dir = os.path.join(self.tmp, "src")
        fs.ensure_dir(source_dir)
        fs.ensure_dir(source_dir)
        write_text(os.path.join(source_dir, "lib.so.1"), "library\n")
        link = os.path.join(source_dir, "lib.so")
        os.symlink("lib.so.1", link)
        destination = os.path.join(destination_dir, "lib.so")
        write_text(destination, "stale\n")
        fs.copy_file(link, destination)
        self.assertTrue(os.path.islink(destination))
        self.assertEqual("lib.so.1", os.readlink(destination))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_falls_back_to_copy_when_link_denied(self):
        """创建链接被拒绝时退化为复制实体，语义仍正确。"""
        import unittest.mock as mock

        destination_dir = os.path.join(self.tmp, "dest")
        fs.ensure_dir(destination_dir)
        write_text(os.path.join(destination_dir, "lib.so.1"), "library\n")
        source_dir = os.path.join(self.tmp, "src")
        fs.ensure_dir(source_dir)
        fs.ensure_dir(source_dir)
        write_text(os.path.join(source_dir, "lib.so.1"), "library\n")
        link = os.path.join(source_dir, "lib.so")
        os.symlink("lib.so.1", link)
        destination = os.path.join(destination_dir, "lib.so")
        with mock.patch("cxx_tools.common.fs.os.symlink",
                        side_effect=OSError("denied")):
            fs.copy_file(link, destination)
        self.assertFalse(os.path.islink(destination))
        with open(destination, "r", encoding="utf-8") as stream:
            self.assertEqual("library\n", stream.read())

    @posix_only("可执行位是 POSIX 语义")
    def test_find_executables_skips_broken_links_and_libraries(self):
        """断开的链接与非可执行目标被跳过，只返回真正的可执行文件。"""
        os.symlink(os.path.join(self.tmp, "missing"),
                   os.path.join(self.tmp, "broken"))
        library = write_text(os.path.join(self.tmp, "libdemo.so"), "lib\n")
        os.chmod(library, 0o755)
        app = write_text(os.path.join(self.tmp, "app"), "app\n")
        os.chmod(app, 0o755)
        self.assertEqual([app], fs.find_executables(self.tmp))


if __name__ == "__main__":
    unittest.main()
