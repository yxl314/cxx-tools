# -*- coding: utf-8 -*-
"""standardize/diff 的单元测试。"""

from pathlib import Path
import tempfile
import unittest


from cxx_tools.common.errors import ConfigError
from cxx_tools.standardize import diff


class TestDiff(unittest.TestCase):
    """unified diff 的对外形态。"""

    def test_make_diff_has_headers_and_changes(self):
        text = diff.make_diff("src/a.cpp", "int a;\n", "int  a;\n")
        self.assertIn("--- a/src/a.cpp", text)
        self.assertIn("+++ b/src/a.cpp", text)
        self.assertIn("-int a;", text)
        self.assertIn("+int  a;", text)

    def test_write_diff_writes_all_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.diff"
            diff.write_diff(str(path), [
                {"path": "src/a.cpp", "original": "int a;\n",
                 "result": "int  a;\n"},
            ])
            self.assertIn("--- a/src/a.cpp", path.read_text(encoding="utf-8"))

    def test_make_diff_normalizes_crlf_content_to_lf(self):
        text = diff.make_diff("src/a.cpp",
                              "int a;\r\nint b;\r\n",
                              "int a;\r\nint  b;\r\n")
        self.assertIn("-int b;", text)
        self.assertIn("+int  b;", text)
        self.assertNotIn("\r", text)
        for line in text.splitlines():
            self.assertFalse(line.endswith("\r"))

    def test_make_diff_returns_empty_for_unchanged_text(self):
        self.assertEqual(diff.make_diff("src/a.cpp", "int a;\n", "int a;\n"),
                         "")

    def test_write_diff_creates_parent_and_skips_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "out.diff"
            diff.write_diff(str(path), [
                {"path": "src/a.cpp", "original": "int a;\n",
                 "result": "int a;\n"},
            ])
            self.assertEqual(path.read_text(encoding="utf-8"), "")

    def test_write_diff_refuses_to_truncate_user_file(self):
        """H1（运行期护栏）：已有非 diff 文件不能被截断。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CMakeLists.txt"
            original = "cmake_minimum_required(VERSION 3.20)\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                diff.write_diff(str(path), [
                    {"path": "src/a.cpp", "original": "int a;\n",
                     "result": "int  a;\n"},
                ])
            self.assertIn("must not overwrite", str(caught.exception))
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_write_diff_allows_previous_diff_and_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / "standardize.diff"
            previous.write_text(
                "--- a/src/a.cpp\n+++ b/src/a.cpp\n", encoding="utf-8")
            diff.write_diff(str(previous), [
                {"path": "src/a.cpp", "original": "int a;\n",
                 "result": "int  a;\n"},
            ])
            self.assertIn("+int  a;",
                          previous.read_text(encoding="utf-8"))
            empty = Path(tmp) / "empty.diff"
            empty.write_text("", encoding="utf-8")
            diff.write_diff(str(empty), [])
            self.assertEqual(empty.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
