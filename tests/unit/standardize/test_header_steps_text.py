# -*- coding: utf-8 -*-
"""头文件内部步骤共享文本工具的行为测试。"""

import unittest


from cxx_tools.standardize.header_steps import _text


class TestHeaderStepsText(unittest.TestCase):
    """行注释拆分和换行处理。"""

    def test_apply_preserving_newlines_keeps_crlf(self):
        result = _text.apply_preserving_newlines(
            "a\r\nb\r\n", lambda text: text.replace("a", "x"))
        self.assertEqual(result, "x\r\nb\r\n")

    def test_apply_preserving_newlines_keeps_lf(self):
        result = _text.apply_preserving_newlines(
            "a\nb\n", lambda text: text.replace("a", "x"))
        self.assertEqual(result, "x\nb\n")

    def test_split_line_comment_ignores_comment_markers_in_strings(self):
        self.assertIsNone(_text.split_line_comment('const char* s = "//";'))
        self.assertEqual(
            _text.split_line_comment("int a = 1; // note"),
            ("int a = 1; ", "//", "note"))

    def test_line_states_marks_block_comment_continuations(self):
        text = "int a; /* note\n   more\n   end */ int b;\n"
        states = _text.line_states(text)
        self.assertEqual(len(states), len(text.split("\n")))
        self.assertEqual(states[0], (False, False, True))
        self.assertEqual(states[1], (False, True, True))
        # 注释在第二行结束：行首仍在注释里，行末已回到代码。
        self.assertEqual(states[2], (False, True, False))
        self.assertEqual(states[3], (False, False, False))

    def test_line_states_marks_multiline_raw_string(self):
        text = 'static const char* s = R"(\n/// not a comment\n)";\nint x;\n'
        states = _text.line_states(text)
        # 原始字符串内部的行是字面量续行，不是注释也不是代码。
        self.assertTrue(states[1][0])
        self.assertFalse(states[1][1])
        # 原始字符串的结束行同样以字面量续行开始。
        self.assertTrue(states[2][0])
        self.assertEqual(states[3], (False, False, False))

    def test_line_states_treats_digit_separator_as_code(self):
        text = "int x = 1'000; /* note\n   more */\n"
        states = _text.line_states(text)
        # 数字分隔符之后的块注释仍能被识别（不能当成字符字面量起点）。
        self.assertEqual(states[0], (False, False, True))
        self.assertEqual(states[1], (False, True, False))

    def test_line_states_handles_preprocessor_line_comment_continuation(self):
        text = "// note \\\n  still note\nint x;\n"
        states = _text.line_states(text)
        self.assertEqual(states[0], (False, False, False))
        self.assertEqual(states[1], (False, False, False))
        self.assertEqual(states[2], (False, False, False))

    def test_line_states_handles_escaped_newline_in_string(self):
        text = 'const char* s = "a\\\nb"; /* note\n   more */\n'
        states = _text.line_states(text)
        self.assertTrue(states[1][0])
        # 字符串在第二行闭合，随后同一行打开块注释，行末仍在注释里。
        self.assertEqual(states[1], (True, False, True))
        self.assertEqual(states[2], (False, True, False))

    def test_block_comment_stats_counts_and_unclosed_flag(self):
        self.assertEqual(
            _text.block_comment_stats("int a; /* x */ int b; /* y\n z */\n"),
            (2, 2, False))
        self.assertEqual(_text.block_comment_stats("int a; /* x\n z\n"),
                         (1, 0, True))
        self.assertEqual(_text.block_comment_stats("int a;\n"), (0, 0, False))

    def test_block_comment_stats_ignores_markers_in_literals(self):
        text = 'const char* s = "/* not a comment */";\nint x;\n'
        self.assertEqual(_text.block_comment_stats(text), (0, 0, False))

    def test_strip_line_comment(self):
        self.assertEqual(_text.strip_line_comment("int a = 1; // note"),
                         "int a = 1; ")
        self.assertEqual(_text.strip_line_comment("int a = 1;"),
                         "int a = 1;")


if __name__ == "__main__":
    unittest.main()
