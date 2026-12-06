# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 条目解析与乱码检测的用例。"""

import unittest

from cxx_tools.common.compile_db.entries import (entry_arguments,
                                                 entry_include_dirs,
                                                 looks_like_mojibake)


class TestMojibakeDetection(unittest.TestCase):
    """latin-1 乱码特征识别。"""

    def test_latin1_mojibake_of_cjk_path_is_detected(self):
        # "中文" 的 UTF-8 字节被按 latin-1 解码后的典型形态。
        self.assertTrue(looks_like_mojibake("æ¡\x8cé\x9d¢/include"))

    def test_utf8_double_byte_lead_marker_is_detected(self):
        self.assertTrue(looks_like_mojibake("cafÃ©/include"))

    def test_plain_accented_path_is_not_flagged(self):
        # 合法的带重音路径（Café/Zürich）不能误判成乱码。
        self.assertFalse(looks_like_mojibake("/home/Café/Zürich"))

    def test_legit_latin1_symbol_pairs_are_not_flagged(self):
        # D15：两个连续的 U+00A0-U+00BF 只是弱信号；°±/«»/µ¶ 是合法字符，
        # 不能仅凭它们把合法数据库判成编码损坏。
        for value in ("°±", "«»", "µ¶", "/home/°±/µ¶.cpp"):
            self.assertFalse(looks_like_mojibake(value), value)

    def test_short_cjk_mojibake_after_utf8_lead_byte_is_still_detected(self):
        # 强信号保留：0xE6（UTF-8 三字节首字节被解码）后跟两个续字节字符。
        self.assertTrue(looks_like_mojibake("æ¡£"))
        self.assertTrue(looks_like_mojibake("æ¡£æ¡\x88"))

    def test_long_continuation_run_is_detected(self):
        # 三个及以上连续续字节字符仍按损坏处理（合法输入几乎不出现）。
        self.assertTrue(looks_like_mojibake("\u00b0\u00b1\u00b2"))

    def test_ascii_path_is_not_flagged(self):
        self.assertFalse(looks_like_mojibake("/home/user/project/src/a.cpp"))


class TestEntryHelpers(unittest.TestCase):
    """条目参数与 -I 目录提取。"""

    def test_entry_arguments_prefers_arguments_then_command(self):
        self.assertEqual(
            entry_arguments({"arguments": ["c++", "-c", "a.cpp"]}),
            ["c++", "-c", "a.cpp"])
        self.assertEqual(
            entry_arguments({"command": "c++ -c a.cpp "}),
            ["c++", "-c", "a.cpp"])
        self.assertIsNone(entry_arguments({}))

    def test_entry_include_dirs_supports_separate_and_glued_forms(self):
        arguments = ["-I", "inc", "-Iglued", "-isystem", "sys",
                     "-isystemglued", "-Dx=1"]
        self.assertEqual(entry_include_dirs(arguments),
                         ["inc", "glued", "sys", "glued"])


class TestCommandFormQuoting(unittest.TestCase):
    """command 字段含引号/空格时不能按 str.split() 拆坏（bug-hunt 2026-11-21）。"""

    def test_quoted_include_path_keeps_single_argument(self):
        arguments = entry_arguments({
            "command": 'g++ -I"/opt/qt include" -c "src a.cpp"',
        })
        self.assertEqual(
            arguments, ["g++", "-I/opt/qt include", "-c", "src a.cpp"])
        self.assertEqual(entry_include_dirs(arguments),
                         ["/opt/qt include"])

    def test_windows_command_backslashes_are_preserved(self):
        from unittest import mock
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=True):
            arguments = entry_arguments({
                "command": 'cl /I C:\\Program Files\\Qt\\include a.cpp',
            })
        self.assertEqual(arguments, [
            "cl", "/I", "C:\\Program", "Files\\Qt\\include", "a.cpp"])


class TestMissingArgumentsUnsupported(unittest.TestCase):
    """缺少 command/arguments 的数据库条目按结构问题报出（bug-hunt 2026-11-21）。"""

    def test_empty_arguments_falls_back_to_command(self):
        self.assertEqual(
            entry_arguments({"arguments": [],
                             "command": "c++ -c a.cpp"}),
            ["c++", "-c", "a.cpp"])

    def test_missing_command_and_arguments_returns_none(self):
        self.assertIsNone(entry_arguments({"file": "src/a.cpp"}))


if __name__ == "__main__":
    unittest.main()
