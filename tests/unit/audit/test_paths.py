# -*- coding: utf-8 -*-
"""``cxx_tools.audit.paths`` 的单元测试。"""

import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.paths import (display_path, ensure_dir, find_executable,
                             is_absolute_path)


class TestPaths(unittest.TestCase):
    """目录创建、路径展示与可执行文件定位。"""

    def test_ensure_dir_creates_nested_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a" / "b"
            self.assertEqual(ensure_dir(target), target)
            self.assertTrue(target.is_dir())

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
