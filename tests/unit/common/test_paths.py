# -*- coding: utf-8 -*-
"""common/paths 的单元测试。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest import mock


from cxx_tools.common import paths
from cxx_tools.common.paths import (EXECUTABLE_BITS, display_path,
                                    ensure_dir, find_executable,
                                    is_absolute_path)


class TestPaths(unittest.TestCase):
    """路径解析与边界判断的对外行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_resolve_relative_value_joins_base(self):
        self.assertEqual(paths.resolve(str(self.root), "a/b"),
                         str(self.root / "a" / "b"))

    def test_is_within_rejects_outside_path(self):
        self.assertTrue(paths.is_within(str(self.root), str(self.root / "a")))
        self.assertFalse(paths.is_within(str(self.root), str(self.root.parent)))

    def test_same_path_normalizes_dot_segments(self):
        self.assertTrue(paths.same_path(str(self.root), str(self.root / ".")))
        self.assertFalse(paths.same_path(str(self.root), str(self.root / "x")))

    def test_is_within_returns_false_on_relative_path_error(self):
        from unittest import mock
        with mock.patch("cxx_tools.common.paths.os.path.relpath",
                        side_effect=ValueError("different drive")):
            self.assertFalse(paths.is_within(str(self.root), str(self.root / "a")))

    def test_is_within_returns_false_for_absolute_relative_path(self):
        # 防御式语义：relpath 返回的"相对路径"若以分隔符开头（Windows 上
        # Python 3.13+ 的 ntpath.isabs 不再把 \foo 当绝对路径），必须按
        # 越界处理为 False，不能混用绝对/相对语义。
        import os
        from unittest import mock
        with mock.patch("cxx_tools.common.paths.os.path.relpath",
                        return_value=os.path.sep + "absolute"):
            self.assertFalse(paths.is_within(str(self.root), str(self.root / "a")))

    def test_is_absolute_path_matches_platform_absolute_semantics(self):
        import os
        self.assertTrue(paths.is_absolute_path(os.path.abspath("x")))
        self.assertFalse(paths.is_absolute_path("x"))
        self.assertFalse(paths.is_absolute_path(""))
        if os.name == "nt":
            # Python 3.13 起 ntpath.isabs("\\foo")/("/foo") 为 False，但
            # rooted path 的实际语义仍是绝对路径。
            self.assertTrue(paths.is_absolute_path("\\rooted"))
            self.assertTrue(paths.is_absolute_path("/rooted"))
        else:
            # POSIX 上反斜杠是合法文件名字符，不能当绝对路径。
            self.assertFalse(paths.is_absolute_path("\\rooted"))
            self.assertTrue(paths.is_absolute_path("/rooted"))


class TestPathHelpers(unittest.TestCase):
    """目录创建、路径展示与可执行文件定位。"""

    def test_ensure_dir_creates_nested_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a" / "b"
            self.assertEqual(ensure_dir(target), target)
            self.assertTrue(target.is_dir())

    def test_ensure_dir_on_existing_directory_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            ensure_dir(Path(tmp))
            self.assertTrue(Path(tmp).is_dir())

    def test_ensure_dir_empty_path_is_noop(self):
        # 空路径解析为当前目录；不创建也不报错。
        ensure_dir("")

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: POSIX 的 os.path.isabs 语义")
    def test_is_absolute_path_posix_semantics(self):
        self.assertTrue(is_absolute_path("/tmp/x"))
        self.assertFalse(is_absolute_path("relative/x"))
        self.assertFalse(is_absolute_path("C:/x"))

    def test_is_absolute_path_windows_rooted_path(self):
        # CPython 3.13+ 的 ntpath.isabs 对 rooted path 返回 False；helper 要
        # 保持"UNIX 风格绝对路径 + Windows 根路径都算绝对"的语义。
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True):
            self.assertTrue(is_absolute_path("/opt/x"))
            self.assertTrue(is_absolute_path("\\tools\\clang"))
            self.assertTrue(is_absolute_path("C:/x"))
            self.assertTrue(is_absolute_path("C:\\x"))
            self.assertFalse(is_absolute_path("relative/x"))

    def test_display_path_inside_root_returns_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Windows 的分隔符是反斜杠，用 Path 比较而不是字面量字符串。
            self.assertEqual(Path(display_path(root / "src" / "a.cpp", root)),
                             Path("src") / "a.cpp")

    def test_display_path_outside_root_returns_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside.txt"
            self.assertEqual(display_path(outside, Path(tmp) / "root"),
                             str(outside))

    def test_find_executable_plain_target_returns_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            executable = root / "demo"
            executable.write_text("fake\n", encoding="utf-8")
            executable.chmod(0o755)
            self.assertEqual(find_executable(root, "demo"), executable.resolve())

    def test_find_executable_windows_branch_adds_exe_suffix(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            exe = root / "demo.exe"
            exe.write_text("fake\n", encoding="utf-8")
            exe.chmod(0o755)
            self.assertEqual(find_executable(root, "demo"), exe.resolve())

    def test_find_executable_target_already_suffixed_is_not_doubled(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            exe = root / "demo.exe"
            exe.write_text("fake\n", encoding="utf-8")
            exe.chmod(0o755)
            self.assertEqual(find_executable(root, "demo.exe"), exe.resolve())
            self.assertFalse((root / "demo.exe.exe").exists())

    def test_find_executable_searches_bin_subdirectory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            exe = root / "bin" / "demo"
            exe.write_text("fake\n", encoding="utf-8")
            exe.chmod(0o755)
            self.assertEqual(find_executable(root, "demo"), exe.resolve())

    def test_find_executable_missing_target_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(find_executable(Path(tmp), "demo"))


    def test_find_executable_empty_target_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(find_executable(Path(tmp), ""))

    def test_find_executable_rglob_fallback_finds_nested_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "nested").mkdir()
            exe = root / "nested" / "demo"
            exe.write_text("fake\n", encoding="utf-8")
            exe.chmod(0o755)
            self.assertEqual(find_executable(root, "demo"), exe.resolve())


if __name__ == "__main__":
    unittest.main()
