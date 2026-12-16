# -*- coding: utf-8 -*-
"""``cxx_tools.common.fs`` 的单元测试：复制/删除/可执行文件扫描与符号链接策略。"""

import errno
import os
import shutil
import stat
import subprocess
import types
import tempfile
import unittest
from unittest import mock


from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import ensure_parent, write_text
from tests.support.pkg.pe import write_pe
from tests.support.pkg.platform import posix_only, windows_only

from cxx_tools.common import fs, paths


class TestFs(unittest.TestCase):
    """文件系统工具的公开函数。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-fs-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


    def _library_link_fixture(self, with_destination=False):
        """准备 ``src/lib.so -> lib.so.1`` 相对链接夹具。

        Args:
            with_destination (bool): 是否同时准备 ``dest/lib.so.1``。

        Returns:
            tuple[str | None, str]: (dest 目录或 None, 链接路径)。
        """
        destination_dir = None
        if with_destination:
            destination_dir = os.path.join(self.tmp, "dest")
            paths.ensure_dir(destination_dir)
            write_text(os.path.join(destination_dir, "lib.so.1"), "library\n")
        source_dir = os.path.join(self.tmp, "src")
        paths.ensure_dir(source_dir)
        write_text(os.path.join(source_dir, "lib.so.1"), "library\n")
        link = os.path.join(source_dir, "lib.so")
        os.symlink("lib.so.1", link)
        return destination_dir, link

    def _make_junction(self, link, target):
        """创建 Windows directory junction；平台/权限不支持时跳过用例。

        Args:
            link (str): junction 路径（不能已存在）。
            target (str): 目标目录（必须存在）。
        """
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", link, target],
            capture_output=True, text=True)
        if result.returncode != 0:
            self.skipTest("mklink /J 不可用：{0}".format(
                (result.stderr or result.stdout).strip()))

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


    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_drops_unresolvable_relative_symlink(self):
        """相对链接的目标不在目标目录时复制实体内容。"""
        _source_dir, link = self._library_link_fixture()
        destination = os.path.join(self.tmp, "dest", "lib.so")
        fs.copy_file(link, destination)
        self.assertFalse(os.path.islink(destination))
        with open(destination, "r", encoding="utf-8") as stream:
            self.assertEqual("library\n", stream.read())

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_replaces_existing_destination_with_link(self):
        """目标已存在且链接可在新位置解开时，先删除再重建链接。"""
        destination_dir, link = self._library_link_fixture(
            with_destination=True)
        destination = os.path.join(destination_dir, "lib.so")
        write_text(destination, "stale\n")
        fs.copy_file(link, destination)
        self.assertTrue(os.path.islink(destination))
        self.assertEqual("lib.so.1", os.readlink(destination))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_falls_back_to_copy_when_link_denied(self):
        """创建链接被拒绝时退化为复制实体，语义仍正确。"""
        import unittest.mock as mock

        destination_dir, link = self._library_link_fixture(
            with_destination=True)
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

    @posix_only("可执行位是 POSIX 语义")
    def test_find_executables_skips_versioned_shared_libraries(self):
        """带版本后缀的共享库（libfoo.so.1）也带可执行位，但仍是库。"""
        for name in ("libdemo.so.1", "libdemo.so.1.2.3", "libdemo.a"):
            path = write_text(os.path.join(self.tmp, name), "lib\n")
            os.chmod(path, 0o755)
        app = write_text(os.path.join(self.tmp, "app"), "app\n")
        os.chmod(app, 0o755)
        self.assertEqual([app], fs.find_executables(self.tmp))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_dereferences_absolute_directory_symlink(self):
        """指向目录的绝对链接复制实体树，不再抛 IsADirectoryError（打包主路径）。"""
        real = os.path.join(self.tmp, "real")
        paths.ensure_dir(real)
        write_text(os.path.join(real, "inner.txt"), "payload\n")
        source = os.path.join(self.tmp, "tree")
        paths.ensure_dir(source)
        os.symlink(real, os.path.join(source, "abs_link"))
        destination = os.path.join(self.tmp, "out")
        fs.copy_tree(source, destination)
        copied = os.path.join(destination, "abs_link")
        self.assertFalse(os.path.islink(copied))
        with open(os.path.join(copied, "inner.txt"), "r",
                  encoding="utf-8") as stream:
            self.assertEqual("payload\n", stream.read())

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_keeps_self_contained_relative_directory_symlink(self):
        """相对目录链接在目标位置能解开时保留为链接，不展开成实体。"""
        source = os.path.join(self.tmp, "tree")
        paths.ensure_dir(os.path.join(source, "lib"))
        write_text(os.path.join(source, "lib", "libdemo.so"), "lib\n")
        os.symlink("lib", os.path.join(source, "lib64"))
        destination = os.path.join(self.tmp, "out")
        # 链接目标先放到目标位置，结果与 os.listdir 的枚举顺序无关。
        paths.ensure_dir(os.path.join(destination, "lib"))
        fs.copy_tree(source, destination)
        link = os.path.join(destination, "lib64")
        self.assertTrue(os.path.islink(link))
        self.assertEqual("lib", os.readlink(link))
        self.assertTrue(os.path.isfile(os.path.join(link, "libdemo.so")))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_dereferences_relative_directory_symlink_outside_tree(self):
        """相对目录链接的目标不在被复制树里时复制实体（顺序无关）。"""
        shared = os.path.join(self.tmp, "src", "inner", "shared")
        paths.ensure_dir(shared)
        write_text(os.path.join(shared, "data.txt"), "payload\n")
        source = os.path.join(self.tmp, "src", "inner", "tree")
        paths.ensure_dir(source)
        os.symlink(os.path.join(os.pardir, "shared"),
                   os.path.join(source, "data_link"))
        destination = os.path.join(self.tmp, "out")
        fs.copy_tree(source, destination)
        copied = os.path.join(destination, "data_link")
        self.assertFalse(os.path.islink(copied))
        with open(os.path.join(copied, "data.txt"), "r",
                  encoding="utf-8") as stream:
            self.assertEqual("payload\n", stream.read())

    @posix_only("符号链接是 POSIX 语义")
    def test_remove_tree_trailing_separator_link_removes_only_link(self):
        """带尾斜杠的目录链接只删链接，不能清空链接目标（越界删除回归）。"""
        target = os.path.join(self.tmp, "target")
        paths.ensure_dir(target)
        write_text(os.path.join(target, "important.txt"), "keep\n")
        link = os.path.join(self.tmp, "link")
        os.symlink(target, link)
        fs.remove_tree(link + os.sep)
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(os.path.isdir(target))
        self.assertEqual(["important.txt"], sorted(os.listdir(target)))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_rejects_absolute_directory_link_self_cycle(self):
        """绝对目录链接指回源树自身时报 ELOOP，不能无限递归（回归）。"""
        source = os.path.join(self.tmp, "tree")
        paths.ensure_dir(source)
        write_text(os.path.join(source, "payload.txt"), "x\n")
        os.symlink(source, os.path.join(source, "self"))
        with self.assertRaises(OSError) as caught:
            fs.copy_tree(source, os.path.join(self.tmp, "out"))
        self.assertEqual(errno.ELOOP, caught.exception.errno)

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_rejects_absolute_directory_link_ancestor_cycle(self):
        """绝对目录链接指向源树祖先（包含源树）时同样立即报环（回归）。"""
        ancestor = os.path.join(self.tmp, "ancestor")
        source = os.path.join(ancestor, "tree")
        paths.ensure_dir(source)
        write_text(os.path.join(source, "payload.txt"), "x\n")
        os.symlink(ancestor, os.path.join(source, "up"))
        with self.assertRaises(OSError) as caught:
            fs.copy_tree(source, os.path.join(self.tmp, "out"))
        self.assertEqual(errno.ELOOP, caught.exception.errno)

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_rejects_link_above_copy_root_cycle(self):
        """R3C-6：链接指向拷贝根之上（父目录）时立即报 ELOOP 并清理目标。

        上一条用例的目标在链接目标之外，``active`` 集合靠"递归一层后撞回
        源树"也能兜成 ELOOP，因此测不出 ``is_within_real`` 祖先判断。这里把
        目标放在链接目标（父目录）内部：缺少祖先判断时会先把新目标目录也
        卷进递归，最终以 RecursionError/ENAMETOOLONG 收场，而不是立即
        ELOOP + 清理半成品。
        """
        base = os.path.join(self.tmp, "project")
        source = os.path.join(base, "tree")
        paths.ensure_dir(source)
        write_text(os.path.join(source, "payload.txt"), "x\n")
        os.symlink(base, os.path.join(source, "up"))
        destination = os.path.join(base, "dist", "out")
        with self.assertRaises(OSError) as caught:
            fs.copy_tree(source, destination)
        self.assertEqual(errno.ELOOP, caught.exception.errno)
        self.assertFalse(os.path.exists(destination))


    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_keeps_dangling_symlink(self):
        """H7：悬空符号链接没有实体可复制，原样保留链接而不是抛错。"""
        source = os.path.join(self.tmp, "src", "dangling")
        paths.ensure_dir(os.path.dirname(source))
        os.symlink("missing.so.1", source)
        destination = os.path.join(self.tmp, "out", "dangling")
        fs.copy_file(source, destination)
        self.assertTrue(os.path.islink(destination))
        self.assertEqual("missing.so.1", os.readlink(destination))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_file_dangling_symlink_reports_clear_error(self):
        """H7：平台不允许建链接时给出带路径的明确错误，而非 FileNotFoundError。"""
        import unittest.mock as mock

        source = os.path.join(self.tmp, "dangling")
        os.symlink("missing", source)
        destination = os.path.join(self.tmp, "out", "dangling")
        with mock.patch("cxx_tools.common.fs.os.symlink",
                        side_effect=OSError(1, "denied")):
            with self.assertRaises(OSError) as caught:
                fs.copy_file(source, destination)
        self.assertIn("dangling symbolic link", str(caught.exception))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_keeps_dangling_symlink_and_completes(self):
        """H7：目录树里的悬空链接按链接复制，打包主路径不中断。"""
        source = os.path.join(self.tmp, "tree")
        paths.ensure_dir(source)
        write_text(os.path.join(source, "a.txt"), "a")
        os.symlink("missing", os.path.join(source, "dangling"))
        destination = os.path.join(self.tmp, "out")
        fs.copy_tree(source, destination)
        self.assertEqual(["a.txt", "dangling"],
                         sorted(os.listdir(destination)))
        self.assertTrue(os.path.islink(
            os.path.join(destination, "dangling")))

    @posix_only("符号链接是 POSIX 语义")
    def test_copy_tree_failure_cleans_newly_created_destination(self):
        """H7：复制失败时不给调用方留半成品目录（目标为本次新建）。"""
        source = os.path.join(self.tmp, "tree")
        paths.ensure_dir(source)
        write_text(os.path.join(source, "payload.txt"), "x\n")
        os.symlink(source, os.path.join(source, "self"))
        destination = os.path.join(self.tmp, "out")
        with self.assertRaises(OSError):
            fs.copy_tree(source, destination)
        self.assertFalse(os.path.exists(destination))

    @windows_only("junction 是 Windows 目录链接语义")
    def test_remove_tree_removes_junction_without_touching_target(self):
        """H6：remove_tree 删 junction 只删重解析点，不清空目标目录。"""
        target = os.path.join(self.tmp, "target")
        paths.ensure_dir(target)
        write_text(os.path.join(target, "keep.txt"), "keep\n")
        junction = os.path.join(self.tmp, "junction")
        self._make_junction(junction, target)
        fs.remove_tree(junction)
        self.assertFalse(os.path.lexists(junction))
        self.assertTrue(os.path.isfile(os.path.join(target, "keep.txt")))

    @windows_only("junction 是 Windows 目录链接语义")
    def test_find_executables_does_not_follow_junction(self):
        """H6：扫描不走进 junction（成环时不能返回重复项/越出根）。"""
        root = os.path.join(self.tmp, "root")
        paths.ensure_dir(os.path.join(root, "sub"))
        write_pe(os.path.join(root, "app.exe"), [])
        self._make_junction(os.path.join(root, "sub", "loop"), root)
        self.assertEqual([os.path.join(root, "app.exe")],
                         fs.find_executables(root))

    @windows_only("junction 是 Windows 目录链接语义")
    def test_copy_tree_rejects_junction_ancestor_cycle(self):
        """H6：junction 与符号链接同策略；成环时立即报 ELOOP 并清理目标。"""
        source = os.path.join(self.tmp, "tree")
        paths.ensure_dir(source)
        write_text(os.path.join(source, "payload.txt"), "x\n")
        self._make_junction(os.path.join(source, "loop"), source)
        destination = os.path.join(self.tmp, "out")
        with self.assertRaises(OSError) as caught:
            fs.copy_tree(source, destination)
        self.assertEqual(errno.ELOOP, caught.exception.errno)
        self.assertFalse(os.path.exists(destination))

    @windows_only("junction 是 Windows 目录链接语义")
    def test_copy_tree_dereferences_absolute_junction(self):
        """H6：绝对 junction 与绝对符号链接同策略（复制实体）。"""
        real = os.path.join(self.tmp, "real")
        paths.ensure_dir(real)
        write_text(os.path.join(real, "inner.txt"), "payload\n")
        source = os.path.join(self.tmp, "tree")
        paths.ensure_dir(source)
        self._make_junction(os.path.join(source, "dirlink"), real)
        destination = os.path.join(self.tmp, "out")
        fs.copy_tree(source, destination)
        copied = os.path.join(destination, "dirlink")
        self.assertFalse(os.path.isjunction(copied))
        self.assertTrue(os.path.isfile(os.path.join(copied, "inner.txt")))


    def test_write_text_writes_utf8_file(self):
        """write_text 是带长路径处理的最小写入口（默认 UTF-8、LF 可指定）。"""
        target = os.path.join(self.tmp, "nested", "note.txt")
        paths.ensure_dir(os.path.dirname(target))
        fs.write_text(target, "中文\n", newline="\n")
        with open(target, "r", encoding="utf-8", newline="") as stream:
            self.assertEqual("中文\n", stream.read())

    def test_remove_tree_clears_readonly_and_retries(self):
        """Windows 语义：首删 PermissionError（只读）→ chmod S_IWRITE → 重试成功。

        清只读属性是 Windows-only 语义；用 ``fake_host`` 固定走该分支（POSIX
        上真实 chmod 不再执行，见 ``test_clear_readonly_is_windows_only``）。
        """
        target = write_text(os.path.join(self.tmp, "readonly.txt"), "x")
        real_unlink = fs.os.unlink
        attempts = []

        def flaky_unlink(path):
            attempts.append(path)
            if len(attempts) == 1:
                raise PermissionError(13, "read only")
            return real_unlink(path)

        with mock.patch.object(fs.os, "unlink", side_effect=flaky_unlink), \
                mock.patch.object(fs.os, "chmod") as chmod, \
                mock.patch.object(fs.time, "sleep"), \
                fake_host(True):
            fs.remove_tree(target)
        self.assertEqual(2, len(attempts))
        # Windows 上 remove_tree 内部用 \\?\ 扩展路径操作（长路径支持），
        # 断言按同一形态比较。
        chmod.assert_called_once_with(paths.extend_path(target), stat.S_IWRITE)
        self.assertFalse(os.path.exists(target))

    @posix_only("POSIX 上删除权限由父目录决定")
    def test_clear_readonly_is_windows_only(self):
        """POSIX 上 ``_clear_readonly`` 不得 chmod 文件（V12 回归）。

        POSIX 删除失败与文件自身权限位无关（典型原因是父目录不可写）；
        旧实现无条件 ``os.chmod(path, S_IWRITE)``，把 644 改成 200。
        """
        target = write_text(os.path.join(self.tmp, "keep.txt"), "x")
        with mock.patch.object(fs.os, "chmod") as chmod:
            fs._clear_readonly(target)
        chmod.assert_not_called()

    @posix_only("POSIX 删除权限由父目录决定")
    def test_remove_tree_failure_keeps_file_mode_on_posix(self):
        """父目录只读导致删除失败时，文件 mode 保持原样（V12 回归）。"""
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root 不受目录权限限制，无法构造删除失败")
        directory = os.path.join(self.tmp, "readonly-parent")
        paths.ensure_dir(directory)
        victim = write_text(os.path.join(directory, "keep.txt"), "payload\n")
        os.chmod(victim, 0o644)
        os.chmod(directory, 0o555)
        # 先恢复目录权限，再用例结束后的临时目录清理才删得掉。
        self.addCleanup(os.chmod, directory, 0o755)
        with mock.patch.object(fs.time, "sleep"):
            with self.assertRaises(PermissionError):
                fs.remove_tree(victim)
        self.assertEqual(0o644, stat.S_IMODE(os.stat(victim).st_mode))

    @windows_only("Windows 只读属性语义")
    def test_clear_readonly_clears_readonly_on_windows(self):
        """Windows 上 ``_clear_readonly`` 仍要清掉只读属性。"""
        target = write_text(os.path.join(self.tmp, "readonly.txt"), "x")
        os.chmod(target, stat.S_IREAD)
        fs._clear_readonly(target)
        self.assertTrue(os.access(target, os.W_OK))

    def test_remove_tree_retries_directory_permission_error(self):
        """目录树删除遇瞬时 PermissionError（被杀软占用）时有限重试后成功。"""
        directory = os.path.join(self.tmp, "retry-tree")
        paths.ensure_dir(directory)
        write_text(os.path.join(directory, "a.txt"), "x")
        real_rmtree = fs.shutil.rmtree
        attempts = []

        def flaky_rmtree(path, **kwargs):
            attempts.append(path)
            if len(attempts) == 1:
                raise PermissionError(13, "in use")
            return real_rmtree(path, **kwargs)

        with mock.patch.object(fs.shutil, "rmtree", side_effect=flaky_rmtree), \
                mock.patch.object(fs.time, "sleep"):
            fs.remove_tree(directory)
        self.assertEqual(2, len(attempts))
        self.assertFalse(os.path.exists(directory))

    @windows_only("Windows 只读属性阻止删除")
    def test_remove_tree_removes_readonly_file_and_tree(self):
        """Windows 只读文件/含只读文件的目录树也能删掉（清只读属性后重试）。"""
        directory = os.path.join(self.tmp, "readonly-tree")
        paths.ensure_dir(directory)
        single = write_text(os.path.join(directory, "locked.txt"), "x")
        os.chmod(single, stat.S_IREAD)
        fs.remove_tree(single)
        self.assertFalse(os.path.exists(single))
        inner = write_text(os.path.join(directory, "inner.txt"), "x")
        os.chmod(inner, stat.S_IREAD)
        fs.remove_tree(directory)
        self.assertFalse(os.path.exists(directory))

    @windows_only("Windows 长路径语义")
    def test_long_path_create_copy_and_remove(self):
        """≥260 字符的深路径：ensure_dir/write_text/copy_tree/remove_tree。"""
        source_root = os.path.join(self.tmp, "long-source")
        paths.ensure_dir(source_root)
        current = source_root
        index = 0
        while len(current) < 300:
            current = os.path.join(
                current, "long-path-segment-{0:04d}".format(index))
            paths.ensure_dir(current)
            index += 1
        payload = os.path.join(current, "payload.txt")
        fs.write_text(payload, "payload\n", newline="\n")
        self.assertTrue(os.path.isfile(paths.extend_path(payload)))
        destination = os.path.join(self.tmp, "long-destination")
        fs.copy_tree(source_root, destination)
        copied = os.path.join(
            destination, os.path.relpath(payload, source_root))
        self.assertTrue(os.path.isfile(paths.extend_path(copied)))
        with open(paths.extend_path(copied), "r",
                  encoding="utf-8") as stream:
            self.assertEqual("payload\n", stream.read())
        fs.remove_tree(destination)
        self.assertFalse(os.path.lexists(paths.extend_path(destination)))


class TestJunctionFallback(unittest.TestCase):
    """Python ≤3.11 无 ``os.path.isjunction`` 时的重解析标签兜底（回归）。

    旧实现用 ``getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0)`` 取常量，而
    标准库 ``stat`` 并不导出该名字，默认值 0 让 ``reparse_tag == mount_point``
    恒 False：Windows 上 junction 一律判不出来，删除/复制/扫描的保护全部失效。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-junction-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    @staticmethod
    def _lstat_info(reparse_tag, attributes=0x400):
        """构造 lstat 结果替身（posixpath.islink 需要 st_mode 存在）。"""
        return types.SimpleNamespace(
            st_file_attributes=attributes,
            st_reparse_tag=reparse_tag,
            st_mode=stat.S_IFDIR)

    def test_junction_tag_helper(self):
        """纯函数：MOUNT_POINT → True，SYMLINK/0 → False，无 reparse 属性 → False。"""
        self.assertTrue(fs._is_junction_attributes(0x400, 0xA0000003))
        self.assertFalse(fs._is_junction_attributes(0x400, 0xA000000C))
        self.assertFalse(fs._is_junction_attributes(0x400, 0))
        self.assertFalse(fs._is_junction_attributes(0, 0xA0000003))

    def test_fallback_detects_mount_point_tag(self):
        """模拟 Python 3.11：没有 isjunction 时按 tag 判定。"""
        cases = (
            (0xA0000003, True),   # MOUNT_POINT（junction）
            (0xA000000C, False),  # SYMLINK（由 islink 处理，不是 junction）
            (0, False),           # 普通目录
        )
        for tag, expected in cases:
            with self.subTest(tag=hex(tag)), \
                    fake_host(True), \
                    mock.patch.object(fs.os.path, "isjunction", None), \
                    mock.patch.object(fs.os, "lstat",
                                      return_value=self._lstat_info(tag)):
                self.assertEqual(expected, fs._is_junction("/proj/link"))

    def test_directory_link_uses_the_same_fallback(self):
        """``_is_directory_link``（remove_tree/copy_tree/find_executables 的
        统一入口）走同一份 junction 判定。"""
        with fake_host(True), \
                mock.patch.object(fs.os.path, "isjunction", None), \
                mock.patch.object(fs.os, "lstat",
                                  return_value=self._lstat_info(0xA0000003)):
            self.assertTrue(fs._is_directory_link("/proj/link"))

    def test_remove_tree_removes_junction_via_fallback(self):
        """3.11 兜底判出 junction 时只删重解析点，不能走 rmtree。"""
        link = os.path.join(self.tmp, "junction-link")
        paths.ensure_dir(link)
        with fake_host(True), \
                mock.patch.object(fs.os.path, "isjunction", None), \
                mock.patch.object(fs.os, "lstat",
                                  return_value=self._lstat_info(0xA0000003)), \
                mock.patch.object(fs.shutil, "rmtree") as rmtree:
            fs.remove_tree(link)
        rmtree.assert_not_called()
        self.assertFalse(os.path.exists(link))


if __name__ == "__main__":
    unittest.main()
