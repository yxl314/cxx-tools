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

    def test_crlf_line_comment_backslash_continuation_stays_masked(self):
        """CRLF 源里行注释以反斜杠续行时，续行仍属于注释（H4）。

        预处理器把 ``\``+CRLF 也当行拼接；只认 ``\``+LF 会把续行当代码，
        rename 会改写注释里的示例调用。
        """
        text = ("int a; // demo OLD_MACRO \\\r\n"
                "std::move(x); OLD_MACRO;\r\n"
                "int b;\r\n")
        out = strip_cpp_literals(text)
        self.assertNotIn("std::move", out)
        second_line = out.split("\r\n")[1]
        self.assertNotIn("OLD_MACRO", second_line)
        self.assertIn("int a;", out)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_crlf_string_continuation_keeps_length_and_newlines(self):
        """CRLF 源里字符串内的反斜杠续行同样要掩码并保留换行（H4）。"""
        text = ('const char *s = "line\\\r\n'
                'continued";\r\nint y;\r\n')
        out = strip_cpp_literals(text)
        self.assertNotIn("continued", out)
        self.assertIn("int y;", out)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_unterminated_raw_string_keeps_length(self):
        text = 'auto s = R"delim(unterminated\nint b;\n'
        out = strip_cpp_literals(text)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_digit_separator_is_code_not_char_literal(self):
        """C++14 ``1'000`` 的数字分隔符是代码，后续代码不能被当字面量屏蔽。"""
        text = "int a = 1'000;\nstd::move(x);\nchar c = 'z';\n"
        out = strip_cpp_literals(text)
        self.assertIn("1'000", out)
        self.assertIn("std::move", out)
        self.assertNotIn("'z'", out)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_digit_separator_in_hex_and_multiple_groups(self):
        """``0xAB'CD`` 与 ``1'000'000`` 都是数字字面量，后续代码保持可见。"""
        text = "int a = 0xAB'CD;\nint b = 1'000'000;\nstd::move(x);\n"
        out = strip_cpp_literals(text)
        self.assertIn("0xAB'CD", out)
        self.assertIn("1'000'000", out)
        self.assertIn("std::move", out)
        self.assertEqual(len(out), len(text))

    def test_prefixed_char_literal_still_masked(self):
        """``L'a'``/``u8'b'`` 等带前缀字符字面量仍按字面量屏蔽。"""
        text = "wchar_t w = L'a';\nchar8_t c = u8'b';\nint y;\nint a = 1'000;\n"
        out = strip_cpp_literals(text)
        self.assertNotIn("L'a'", out)
        self.assertNotIn("u8'b'", out)
        self.assertIn("int y;", out)
        self.assertIn("1'000", out)
        self.assertEqual(len(out), len(text))


if __name__ == "__main__":
    unittest.main()
