# -*- coding: utf-8 -*-
"""common/toml_parser 的单元测试。"""

import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

# 三仓库共用的规范版解析器哈希；单仓修改解析器文件会让本文件测试立刻变红。
TOML_PARSER_SHA256 = (
    "c7d8c44e66b94eafdd9d26a7421866a90b514091a87318f6c59222b8a976da31")
TOML_PARSER_PATH = (Path(PROJECT_ROOT) / "src" / "cxx_tools" / "common"
                    / "toml_parser.py")

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import toml_parser


class TestTomlParser(unittest.TestCase):
    """内置 TOML 子集解析器的公开行为。"""

    def test_loads_tables_arrays_and_comments(self):
        data = toml_parser.loads(
            'name = "demo"  # 行尾注释\n'
            'values = ["a", ["b", "c"],]\n'
            '[test.env]\nQT_QPA_PLATFORM = "offscreen"\n')
        self.assertEqual(data["name"], "demo")
        self.assertEqual(data["values"], ["a", ["b", "c"]])
        self.assertEqual(data["test"]["env"]["QT_QPA_PLATFORM"], "offscreen")

    def test_brackets_inside_strings_are_not_structural(self):
        data = toml_parser.loads(
            'array = ["[", "]", "x, y"]\n'
            'table = { key = "[not a bracket]" }\n')
        self.assertEqual(data["array"], ["[", "]", "x, y"])
        self.assertEqual(data["table"], {"key": "[not a bracket]"})

    def test_invalid_document_raises_toml_error(self):
        with self.assertRaises(toml_parser.TomlError):
            toml_parser.loads("key = [")

    def test_load_file_reads_existing_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.toml"
            path.write_text('x = 1\n', encoding="utf-8")
            self.assertEqual(toml_parser.load_file(str(path)), {"x": 1})

    def test_load_file_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.toml"
            bom = Path(tmp) / "bom.toml"
            plain.write_bytes(b'name = "demo"\nvalue = 1\n')
            bom.write_bytes(b"\xef\xbb\xbf" + b'name = "demo"\nvalue = 1\n')
            self.assertEqual(toml_parser.load_file(str(bom)),
                             {"name": "demo", "value": 1})
            self.assertEqual(toml_parser.load_file(str(bom)),
                             toml_parser.load_file(str(plain)))

    def test_load_file_with_bom_and_invalid_toml_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.toml"
            path.write_bytes(b"\xef\xbb\xbfkey = [")
            with self.assertRaises(toml_parser.TomlError):
                toml_parser.load_file(str(path))

    def test_load_file_rejects_non_utf8_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "latin1.toml"
            path.write_bytes(b'name = "caf\xe9"\n')
            with self.assertRaises(toml_parser.TomlError):
                toml_parser.load_file(str(path))

    def test_duplicate_table_headers_are_rejected(self):
        for text in (
                "[a]\nx = 1\n[a]\ny = 2\n",
                "[a.b]\nx = 1\n[a.b]\ny = 2\n",
                "[a]\nx = 1\n[a.b]\ny = 2\n[a]\nz = 3\n"):
            with self.assertRaises(toml_parser.TomlError):
                toml_parser.loads(text)

    def test_parent_table_after_subtable_is_allowed(self):
        self.assertEqual(
            toml_parser.loads("[a.b]\nx = 1\n[a]\ny = 2\n"),
            {"a": {"b": {"x": 1}, "y": 2}})

    def test_dotted_table_name_allows_spaces_around_dots(self):
        self.assertEqual(toml_parser.loads("[a . b]\nx = 1\n"),
                         {"a": {"b": {"x": 1}}})

    def test_inline_table_cannot_be_extended_by_table_header(self):
        with self.assertRaises(toml_parser.TomlError):
            toml_parser.loads("a = {x = 1}\n[a.b]\ny = 2\n")

    def test_nested_inline_table_is_parsed(self):
        self.assertEqual(
            toml_parser.loads(
                'a = {b = {c = 1}, d = [1, 2], e = "x"}\n'),
            {"a": {"b": {"c": 1}, "d": [1, 2], "e": "x"}})
        # 合法整数写法照常解析。
        self.assertEqual(toml_parser.loads("a = 0\nb = -5\nc = +7\n"),
                         {"a": 0, "b": -5, "c": 7})

    def test_inline_table_trailing_comma_is_rejected(self):
        # 规范版按严格 TOML 拒绝行内表尾逗号（tomllib 同样报错）。
        for text in ("a = {x = 1,}\n", "a = {x = 1, }\n"):
            with self.assertRaises(toml_parser.TomlError) as caught:
                toml_parser.loads(text)
            self.assertEqual(caught.exception.line, 1)

    def test_inline_table_must_be_on_single_line(self):
        with self.assertRaises(toml_parser.TomlError):
            toml_parser.loads("a = {x = 1,\n y = 2}\n")

    def test_integer_leading_zero_is_rejected(self):
        # 规范版按严格 TOML 拒绝前导零整数（tomllib 同样报错）。
        for text in ("a = 01\n", "a = -01\n"):
            with self.assertRaises(toml_parser.TomlError) as caught:
                toml_parser.loads(text)
            self.assertIn("line 1", str(caught.exception))

    def test_quoted_keys_are_unquoted(self):
        data = toml_parser.loads(
            '"name" = "demo"\n'
            "b = { \"c d\" = 1, 'e.f' = 2 }\n")
        self.assertEqual(data, {
            "name": "demo",
            "b": {"c d": 1, "e.f": 2},
        })

    def test_dotted_assignment_keys_nest(self):
        self.assertEqual(toml_parser.loads("a.b.c = 1\n"),
                         {"a": {"b": {"c": 1}}})

    def test_number_forms_match_toml(self):
        # 规范版支持浮点、进制整数与下划线分隔（旧实现仅支持十进制）。
        data = toml_parser.loads(
            "a = 1_000\n"
            "b = 0x10\n"
            "c = 0o17\n"
            "d = 0b101\n"
            "e = 1.5\n"
            "f = -2e3\n"
            "g = inf\n"
            "h = nan\n")
        self.assertEqual(data["a"], 1000)
        self.assertEqual(data["b"], 16)
        self.assertEqual(data["c"], 15)
        self.assertEqual(data["d"], 5)
        self.assertEqual(data["e"], 1.5)
        self.assertEqual(data["f"], -2000.0)
        self.assertEqual(data["g"], float("inf"))
        self.assertNotEqual(data["h"], data["h"])  # nan != nan

    def test_errors_report_source_line_numbers(self):
        with self.assertRaises(toml_parser.TomlError) as caught:
            toml_parser.loads('ok = 1\nbad = nope\n')
        self.assertEqual(caught.exception.line, 2)
        self.assertIn("line 2", str(caught.exception))
        with self.assertRaises(toml_parser.TomlError) as caught:
            toml_parser.loads('ok = 1\nbad = "\\q"\n')
        self.assertEqual(caught.exception.line, 2)
        with self.assertRaises(toml_parser.TomlError) as caught:
            toml_parser.loads('a = [1,\n2\n')
        self.assertEqual(caught.exception.line, 1)

    def test_deeply_nested_values_raise_toml_error(self):
        text = "a = " + "[" * 200 + "]" * 200 + "\n"
        with self.assertRaises(toml_parser.TomlError):
            toml_parser.loads(text)

    def test_crlf_input_is_parsed(self):
        self.assertEqual(
            toml_parser.loads('a = [1,\r\n 2]\r\nb = "x"\r\n'),
            {"a": [1, 2], "b": "x"})

    def test_invalid_table_headers_raise(self):
        for text in ("[unterminated\n", "[]\n"):
            with self.assertRaises(toml_parser.TomlError):
                toml_parser.loads(text)

    def test_invalid_key_raises(self):
        with self.assertRaises(toml_parser.TomlError):
            toml_parser.loads("bad key = 2\n")

    def test_duplicate_key_raises(self):
        with self.assertRaises(toml_parser.TomlError):
            toml_parser.loads("key = 1\nkey = 2\n")

    def test_multiline_array_value_is_joined(self):
        self.assertEqual(toml_parser.loads("a = [1,\n 2]\n"), {"a": [1, 2]})

    def test_blank_lines_and_comments_are_ignored(self):
        self.assertEqual(toml_parser.loads("\n# comment\nkey = 1\n"),
                         {"key": 1})


class TestParserHashGuard(unittest.TestCase):
    """解析器文件跨仓库逐字节一致的护栏（任一仓库单独改动都会失败）。"""

    def test_parser_file_matches_pinned_sha256(self):
        content = TOML_PARSER_PATH.read_bytes()
        # 仓库内容固定为 LF；Windows 检出时 core.autocrlf 可能转成 CRLF，这里
        # 只做行尾归一化，避免把平台换行差异误判成解析器内容漂移。
        digest = hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()
        self.assertEqual(
            TOML_PARSER_SHA256, digest,
            "解析器文件与三仓库规范版不一致：修改必须同步三处并更新哈希常量")
        head = content[:2048].decode("utf-8", "replace")
        self.assertIn("逐字节一致", head)
        self.assertIn("三处同步", head)


if __name__ == "__main__":
    unittest.main()
