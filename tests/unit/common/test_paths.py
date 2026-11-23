# -*- coding: utf-8 -*-
"""common/paths 的单元测试。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import paths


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

    def test_is_abs_path_matches_platform_absolute_semantics(self):
        import os
        self.assertTrue(paths.is_abs_path(os.path.abspath("x")))
        self.assertFalse(paths.is_abs_path("x"))
        self.assertFalse(paths.is_abs_path(""))
        if os.name == "nt":
            # Python 3.13 起 ntpath.isabs("\\foo")/("/foo") 为 False，但
            # rooted path 的实际语义仍是绝对路径。
            self.assertTrue(paths.is_abs_path("\\rooted"))
            self.assertTrue(paths.is_abs_path("/rooted"))
        else:
            # POSIX 上反斜杠是合法文件名字符，不能当绝对路径。
            self.assertFalse(paths.is_abs_path("\\rooted"))
            self.assertTrue(paths.is_abs_path("/rooted"))


if __name__ == "__main__":
    unittest.main()
