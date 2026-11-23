# -*- coding: utf-8 -*-
"""头文件内部步骤共享文本工具的行为测试。"""

from pathlib import Path
import sys
import unittest


from cxx_tools.standardize.header_steps import _text


class TestHeaderStepsText(unittest.TestCase):
    """注释屏蔽、行注释拆分和换行处理。"""

    def test_apply_preserving_newlines_keeps_crlf(self):
        result = _text.apply_preserving_newlines(
            "a\r\nb\r\n", lambda text: text.replace("a", "x"))
        self.assertEqual(result, "x\r\nb\r\n")

    def test_apply_preserving_newlines_keeps_lf(self):
        result = _text.apply_preserving_newlines(
            "a\nb\n", lambda text: text.replace("a", "x"))
        self.assertEqual(result, "x\nb\n")

    def test_mask_comments_strings_preserves_position_and_newlines(self):
        source = 'int a = 1; // comment\nconst char* s = "//";\n'
        masked = _text.mask_comments_strings(source)
        self.assertEqual(len(masked), len(source))
        self.assertEqual(masked.count("\n"), source.count("\n"))
        self.assertIn("int a = 1;", masked)
        self.assertNotIn("comment", masked)
        self.assertNotIn("//", masked)

    def test_split_line_comment_ignores_comment_markers_in_strings(self):
        self.assertIsNone(_text.split_line_comment('const char* s = "//";'))
        self.assertEqual(
            _text.split_line_comment("int a = 1; // note"),
            ("int a = 1; ", "//", "note"))

    def test_strip_line_comment(self):
        self.assertEqual(_text.strip_line_comment("int a = 1; // note"),
                         "int a = 1; ")
        self.assertEqual(_text.strip_line_comment("int a = 1;"),
                         "int a = 1;")


if __name__ == "__main__":
    unittest.main()
