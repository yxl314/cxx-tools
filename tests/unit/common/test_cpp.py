# -*- coding: utf-8 -*-
"""common/cpp.py 的直接单元测试。

``strip_cpp_literals`` 是 audit 规则扫描与 standardize 头文件步骤共用的
词法屏蔽实现；这里直接锁定它的对外契约：输出与原文等长、换行保留，
注释/字符串/字符/原始字符串都被替换成空格，未闭合输入也不能吞掉长度。
"""

import unittest

from cxx_tools.common.cpp import strip_cpp_literals


class TestStripCppLiterals(unittest.TestCase):
    """strip_cpp_literals 的等长、换行与字面量边界。"""

    def test_comments_and_literals_are_masked(self):
        text = ('int x = 1;  // std::move\n'
                'const char *s = "std::move";\n'
                '/* std::move */\n'
                'char c = \'m\';\n')
        out = strip_cpp_literals(text)
        self.assertNotIn("std::move", out)
        self.assertNotIn("'m'", out)
        self.assertIn("int x = 1;", out)
        self.assertIn("const char *s =", out)

    def test_output_keeps_length_and_newlines(self):
        text = ('int x = 1; // comment\n'
                'const char *s = "line\\\n'
                'continued";\n'
                '/* block\n   comment */\n'
                'int y;\n')
        out = strip_cpp_literals(text)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_plain_code_is_unchanged(self):
        text = "int f(int a) { return a + 1; }\n"
        self.assertEqual(strip_cpp_literals(text), text)

    def test_escaped_quote_does_not_close_string_early(self):
        text = 'const char *s = "a\\" std::move b";\nint y;\n'
        out = strip_cpp_literals(text)
        self.assertNotIn("std::move", out)
        self.assertIn("int y;", out)
        self.assertEqual(len(out), len(text))

    def test_escaped_char_is_masked(self):
        text = "char c = '\\'';\nint y;\n"
        out = strip_cpp_literals(text)
        self.assertNotIn("'", out)
        self.assertIn("int y;", out)
        self.assertEqual(len(out), len(text))

    def test_raw_string_with_embedded_quotes_is_masked(self):
        text = 'auto s = R"(a " std::move(x))";\nint y;\n'
        out = strip_cpp_literals(text)
        self.assertNotIn("std::move", out)
        self.assertIn("int y;", out)
        self.assertEqual(len(out), len(text))

    def test_raw_string_with_delimiter_is_masked(self):
        text = 'auto s = u8R"delim(alpha "beta")delim";\nint y;\n'
        out = strip_cpp_literals(text)
        self.assertNotIn("beta", out)
        self.assertIn("int y;", out)
        self.assertEqual(len(out), len(text))

    def test_unterminated_block_comment_keeps_length(self):
        text = "int a; /* unterminated\nint b;\n"
        out = strip_cpp_literals(text)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_unterminated_string_keeps_length(self):
        text = 'const char *s = "unterminated\nint b;\n'
        out = strip_cpp_literals(text)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_line_comment_backslash_continuation_stays_masked(self):
        """行注释以反斜杠续行时，续行仍属于注释（C++ 行拼接语义）。"""
        text = "int a; // demo \\\nstd::move(x);\nint b;\n"
        out = strip_cpp_literals(text)
        self.assertNotIn("std::move", out)
        self.assertIn("int a;", out)
        self.assertIn("int b;", out)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_unterminated_raw_string_keeps_length(self):
        text = 'auto s = R"delim(unterminated\nint b;\n'
        out = strip_cpp_literals(text)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))


if __name__ == "__main__":
    unittest.main()
