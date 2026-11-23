# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.support.toml_parser.load_file`` 的单元测试：文件解码与 BOM。"""

import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

# 三仓库共用的规范版解析器哈希；单仓修改解析器文件会让本文件测试立刻变红。
TOML_PARSER_SHA256 = (
    "c7d8c44e66b94eafdd9d26a7421866a90b514091a87318f6c59222b8a976da31")
TOML_PARSER_PATH = (Path(PROJECT_ROOT) / "src" / "cxx_tools" / "pkg" / "support"
                    / "toml_parser.py")

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fs import write_bytes, write_text

from cxx_tools.pkg.support.toml_parser import TomlError, load_file, loads

BOM = b"\xef\xbb\xbf"


class TestLoadFile(unittest.TestCase):
    """load_file 的 UTF-8 解码契约（含可选的 BOM）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-toml-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _write(self, name, payload):
        """把字节写入临时文件并返回路径。"""
        return write_bytes(os.path.join(self.tmp, name), payload)

    def test_load_file_reads_plain_utf8(self):
        """无 BOM 的 UTF-8 配置按原样解析。"""
        path = write_text(
            os.path.join(self.tmp, "plain.toml"),
            '[project]\nname= "demo"\n')
        self.assertEqual({"project": {"name": "demo"}}, load_file(path))

    def test_load_file_accepts_utf8_bom(self):
        """带 UTF-8 BOM 的配置正常解析，结果与无 BOM 时一致。"""
        body = b'[project]\nname= "demo"\nversion= "1.2.3"\n'
        plain = self._write("plain.toml", body)
        with_bom = self._write("bom.toml", BOM + body)
        self.assertEqual(load_file(plain), load_file(with_bom))
        self.assertEqual("demo", load_file(with_bom)["project"]["name"])

    def test_load_file_bom_with_invalid_toml_raises(self):
        """BOM 不会掩盖非法 TOML：语法错误仍抛 TomlError。"""
        path = self._write("broken.toml", BOM + b"[project\nname= 1\n")
        with self.assertRaises(TomlError):
            load_file(path)

    def test_load_file_invalid_utf8_raises_toml_error(self):
        """非 UTF-8 字节按 TomlError 报出，不泄漏 UnicodeDecodeError。"""
        path = self._write("latin1.toml", b'[project]\nname= "\xff"\n')
        with self.assertRaises(TomlError):
            load_file(path)


class TestLoadsTableSemantics(unittest.TestCase):
    """``loads`` 的 TOML 表语义：重复表/内联表扩展/行号。"""

    def test_duplicate_table_header_raises_with_line(self):
        """重复表头不再静默合并，报错并带表头所在行号。"""
        with self.assertRaises(TomlError) as caught:
            loads('[a]\nx = 1\n\n[a]\ny = 2\n')
        self.assertIn("duplicate table definition: a", str(caught.exception))
        self.assertEqual(4, caught.exception.line)

    def test_duplicate_nested_table_header_raises(self):
        """嵌套表头重复定义同样报错。"""
        with self.assertRaises(TomlError) as caught:
            loads('[a.b]\nx = 1\n[a.b]\ny = 2\n')
        self.assertIn("duplicate table definition: a.b",
                      str(caught.exception))
        self.assertEqual(3, caught.exception.line)

    def test_parent_table_after_child_is_allowed(self):
        """父表可以在子表之后定义（TOML 允许）。"""
        self.assertEqual(
            {"a": {"b": {"x": 1}, "y": 2}},
            loads('[a.b]\nx = 1\n[a]\ny = 2\n'))

    def test_inline_table_cannot_be_extended_by_header(self):
        """内联表是不可变命名空间：a = {x=1} 后不能再用 [a] 追加。"""
        with self.assertRaises(TomlError) as caught:
            loads('a = {x = 1}\n[a]\ny = 2\n')
        self.assertIn("cannot extend inline table: a", str(caught.exception))
        self.assertEqual(2, caught.exception.line)

    def test_inline_table_cannot_be_extended_by_child_header(self):
        """a = {x=1} 之后 [a.b] 同样报错。"""
        with self.assertRaises(TomlError):
            loads('a = {x = 1}\n[a.b]\ny = 2\n')

    def test_nested_inline_table_cannot_be_extended(self):
        """嵌套内联表的子路径也不能被表头扩展。"""
        with self.assertRaises(TomlError):
            loads('a = {b = {x = 1}}\n[a.b]\ny = 2\n')

    def test_table_name_allows_whitespace_around_dots(self):
        """[a . b] 与 [a.b] 等价。"""
        self.assertEqual({"a": {"b": {"x": 1}}},
                         loads('[a . b]\nx = 1\n'))

    def test_value_error_gets_line_number(self):
        """值解析错误补上所在行号。"""
        with self.assertRaises(TomlError) as caught:
            loads('[a]\nx = "bad \\q"\n')
        self.assertEqual(2, caught.exception.line)
        self.assertIn("invalid escape", str(caught.exception))

    def test_duplicate_table_detected_with_crlf(self):
        """CRLF 输入同样能检测重复表头。"""
        with self.assertRaises(TomlError) as caught:
            loads('[a]\r\nx = 1\r\n[a]\r\ny = 2\r\n')
        self.assertEqual(3, caught.exception.line)

    def test_duplicate_key_still_raises(self):
        """同一表内重复键仍按 TomlError 报出。"""
        with self.assertRaises(TomlError) as caught:
            loads('[a]\nx = 1\nx = 2\n')
        self.assertEqual(3, caught.exception.line)

    def test_strict_toml_rejects_lenient_forms(self):
        """规范版按严格 TOML 拒绝行内表尾逗号与前导零整数。"""
        for text in ("x = {a = 1,}\n", "x = 01\n", "x = -01\n"):
            with self.assertRaises(TomlError) as caught:
                loads(text)
            self.assertEqual(1, caught.exception.line)

    def test_inline_table_must_be_on_single_line(self):
        """行内表跨行在严格 TOML 下非法。"""
        with self.assertRaises(TomlError):
            loads("x = {a = 1,\n b = 2}\n")

    def test_quoted_keys_are_unquoted(self):
        """引号键（含空格与点号）解析为字面键名。"""
        self.assertEqual(
            {"name": "demo", "b": {"c d": 1, "e.f": 2}},
            loads('"name" = "demo"\nb = { "c d" = 1, \'e.f\' = 2 }\n'))

    def test_dotted_assignment_keys_nest(self):
        """点分键 a.b.c = 1 逐层建表。"""
        self.assertEqual({"a": {"b": {"c": 1}}}, loads("a.b.c = 1\n"))

    def test_number_forms_match_toml(self):
        """支持浮点、进制整数与下划线分隔数字。"""
        data = loads("a = 1_000\nb = 0x10\nc = 0o17\nd = 0b101\n"
                     "e = 1.5\nf = -2e3\ng = inf\nh = nan\n")
        self.assertEqual(1000, data["a"])
        self.assertEqual(16, data["b"])
        self.assertEqual(15, data["c"])
        self.assertEqual(5, data["d"])
        self.assertEqual(1.5, data["e"])
        self.assertEqual(-2000.0, data["f"])
        self.assertEqual(float("inf"), data["g"])
        self.assertNotEqual(data["h"], data["h"])  # nan != nan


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
