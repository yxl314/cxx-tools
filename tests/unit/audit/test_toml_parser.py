# -*- coding: utf-8 -*-
"""``cxx_tools.audit.toml_parser`` 的单元测试（Python 3.8 可用的 TOML 子集）。"""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# 三仓库共用的规范版解析器哈希；单仓修改解析器文件会让本文件测试立刻变红。
TOML_PARSER_SHA256 = (
    "c7d8c44e66b94eafdd9d26a7421866a90b514091a87318f6c59222b8a976da31")
TOML_PARSER_PATH = (Path(PROJECT_ROOT) / "src" / "cxx_tools" / "audit"
                    / "toml_parser.py")

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.toml_parser import TomlError, load_file, loads

EXAMPLES_DIR = Path(PROJECT_ROOT) / "examples" / "audit"


class TestLoads(unittest.TestCase):
    """TOML 文本解析。"""

    def test_tables_and_dotted_tables_nest(self):
        data = loads(
            "[tidy]\nenabled = true\n[tidy.groups]\n"
            "null_pointer = true\n")
        self.assertEqual(data, {
            "tidy": {"enabled": True,
                     "groups": {"null_pointer": True}},
        })

    def test_inline_table_and_multiline_array(self):
        data = loads(
            'target_args = { b = ["probe"], c = [] }\n'
            "rules = [\n"
            '  "enum_class",  # 注释不影响数组解析\n'
            '  "lambda",\n'
            "]\n")
        self.assertEqual(data["target_args"],
                         {"b": ["probe"], "c": []})
        self.assertEqual(data["rules"], ["enum_class", "lambda"])

    def test_scalar_types(self):
        data = loads(
            'a = "hello"\n'
            "b = 'literal'\n"
            "c = -7\n"
            "d = false\n"
            "e = 42\n")
        self.assertEqual(data, {"a": "hello", "b": "literal", "c": -7,
                                "d": False, "e": 42})

    def test_string_escapes(self):
        data = loads(
            'a = "line\\n\\tquote\\"slash\\\\'
            'unicode\\u4e2d\\U0001F600"\n')
        self.assertEqual(data["a"],
                         'line\n\tquote"slash\\unicode中😀')

    def test_comments_and_blank_lines_are_ignored(self):
        data = loads("# header\n\n[tidy] # tail\nk = 1 # inline\n")
        self.assertEqual(data, {"tidy": {"k": 1}})

    def test_empty_input_returns_empty_dict(self):
        self.assertEqual(loads(""), {})

    def test_crlf_input_is_parsed(self):
        data = loads("[tidy]\r\nenabled = false\r\n")
        self.assertEqual(data, {"tidy": {"enabled": False}})

    def test_duplicate_key_raises(self):
        with self.assertRaises(TomlError):
            loads("a = 1\na = 2\n")

    def test_table_conflicting_with_value_raises(self):
        with self.assertRaises(TomlError):
            loads("a = 1\n[a]\n")

    def test_invalid_syntax_raises(self):
        for text in ("a = 1 trailing\n", "a = \n",
                     'a = "unterminated\n', "a = unknown\n",
                     "[tidy\n", "= 1\n"):
            with self.assertRaises(TomlError):
                loads(text)

    def test_invalid_escape_and_unicode_range_raise(self):
        for text in ('a = "\\q"\n', 'a = "\\u12"\n',
                     'a = "\\uD800"\n'):
            with self.assertRaises(TomlError):
                loads(text)

    def test_integer_out_of_64_bit_range_raises(self):
        with self.assertRaises(TomlError):
            loads("a = 9223372036854775808\n")

    def test_number_forms_match_toml(self):
        # 十进制/十六进制/八进制/二进制整数、下划线分隔、浮点与 inf/nan。
        data = loads(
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

    def test_invalid_number_forms_raise(self):
        for text in ("a = 01\n", "a = 0x\n", "a = 1__0\n", "a = .5\n"):
            with self.assertRaises(TomlError) as ctx:
                loads(text)
            self.assertIn("line 1", str(ctx.exception))

    def test_duplicate_table_headers_raise_with_line(self):
        for text, lineno in (
                ("[a]\nb = 1\n[a]\nc = 2\n", 3),
                ("[a.b]\nx = 1\n[a.b]\ny = 2\n", 3)):
            with self.assertRaises(TomlError) as ctx:
                loads(text)
            self.assertIn("line %d" % lineno, str(ctx.exception))

    def test_parent_table_after_subtable_is_allowed(self):
        # TOML 允许先声明子表、后显式声明父表。
        data = loads("[a.b]\nx = 1\n[a]\ny = 2\n")
        self.assertEqual(data, {"a": {"b": {"x": 1}, "y": 2}})

    def test_dotted_table_names_allow_whitespace(self):
        data = loads("[ a . b . c ]\nx = 1\n")
        self.assertEqual(data, {"a": {"b": {"c": {"x": 1}}}})

    def test_quoted_keys_are_unquoted(self):
        data = loads('"name" = "demo"\n'
                     "a = { \"b c\" = 1, 'd.e' = 2 }\n")
        self.assertEqual(data, {
            "name": "demo",
            "a": {"b c": 1, "d.e": 2},
        })

    def test_dotted_assignment_keys_nest(self):
        data = loads("a.b.c = 1\n")
        self.assertEqual(data, {"a": {"b": {"c": 1}}})

    def test_inline_table_rejects_invalid_forms(self):
        for text in ("a = { b = 1, }\n",
                     "a = { b = 1,\n c = 2 }\n",
                     "a = { b = 1, b = 2 }\n",
                     "a = { b }\n"):
            with self.assertRaises(TomlError) as ctx:
                loads(text)
            self.assertIn("line 1", str(ctx.exception))

    def test_parse_errors_carry_line_numbers(self):
        cases = {
            "a = unknown\n": 1,
            "[a]\nb = 1\nc = ?\n": 3,
            "a = [1, 2\n": 1,
            "a = 1 trailing\n": 1,
        }
        for text, lineno in cases.items():
            with self.assertRaises(TomlError) as ctx:
                loads(text)
            self.assertIn("line %d" % lineno, str(ctx.exception))

    def test_unsupported_toml_syntax_is_rejected_with_line(self):
        # 解析器只覆盖配置用到的子集；日期时间/数组表/多行字符串应明确报错。
        for text in ("[[array_of_tables]]\n", "a = 2026-11-21\n",
                     'a = """x"""\n'):
            with self.assertRaises(TomlError) as ctx:
                loads(text)
            self.assertIn("line 1", str(ctx.exception))

    def test_value_nesting_too_deep_raises(self):
        text = "a = " + "[" * 80 + "]" * 80 + "\n"
        with self.assertRaises(TomlError):
            loads(text)


class TestLoadFile(unittest.TestCase):
    """文件读取、BOM 与编码处理。"""

    def test_plain_utf8_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.toml"
            path.write_text('[project]\nname = "demo"\n', encoding="utf-8")
            self.assertEqual(load_file(path),
                             {"project": {"name": "demo"}})

    def test_utf8_bom_file_is_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.toml"
            path.write_bytes(
                b"\xef\xbb\xbf[tidy]\nenabled = false\n")
            self.assertEqual(load_file(path), {"tidy": {"enabled": False}})

    def test_invalid_utf8_raises_toml_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.toml"
            path.write_bytes(b"[a]\nkey = \"\xff\"\n")
            with self.assertRaises(TomlError):
                load_file(path)

    def test_missing_file_raises_oserror(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                load_file(Path(tmp) / "missing.toml")

    def test_repository_examples_are_parsable(self):
        examples = sorted(EXAMPLES_DIR.glob("*.toml"))
        self.assertTrue(examples)
        for path in examples:
            with self.subTest(example=path.name):
                data = load_file(path)
                self.assertIsInstance(data, dict)


class TestStrictTableSemantics(unittest.TestCase):
    """与 tomllib 一致的表/行内表/点分键严格性（bug-hunt 2026-11-21）。"""

    def test_inline_table_cannot_be_extended_by_header(self):
        for text in ("a = { x = 1 }\n[a]\ny = 2\n",
                     "a = { x = 1 }\n[a.b]\ny = 2\n",
                     "a = { b = { c = 1 } }\n[a.b.d]\ny = 2\n"):
            with self.assertRaises(TomlError) as ctx:
                loads(text)
            self.assertIn("line 2", str(ctx.exception))

    def test_dotted_key_created_table_cannot_be_redefined(self):
        for text in ("a.b = 1\n[a]\nc = 2\n",
                     "a.b = 1\n[a.b]\nc = 2\n"):
            with self.assertRaises(TomlError):
                loads(text)

    def test_dotted_key_table_allows_sibling_subtable_header(self):
        data = loads("a.b = 1\n[a.c]\nd = 2\n")
        self.assertEqual(data, {"a": {"b": 1, "c": {"d": 2}}})

    def test_subtable_before_parent_table_is_allowed(self):
        data = loads("[a.b]\nx = 1\n[a]\ny = 2\n")
        self.assertEqual(data, {"a": {"b": {"x": 1}, "y": 2}})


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
