# -*- coding: utf-8 -*-
"""standardize_tool/diff 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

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


if __name__ == "__main__":
    unittest.main()
