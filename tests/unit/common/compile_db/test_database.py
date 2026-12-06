# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 数据库读写与校验的用例。"""

import json
import unittest
from pathlib import Path

from cxx_tools.common.compile_db.database import (database_path,
                                                  database_source_files,
                                                  describe_db_problems,
                                                  inspect_database,
                                                  load_entries,
                                                  validate_database,
                                                  write_database)
from tests.support.audit.project import temp_project, write_text
from tests.support.common import TempRootCase, temp_root


class TestValidateCompileDb(unittest.TestCase):
    """数据库健全性校验。"""

    def _write_db(self, root: Path, entries) -> Path:
        """写出编译数据库并返回路径。"""
        path = root / "compile_commands.json"
        write_text(path, json.dumps(entries, ensure_ascii=False))
        return path

    def test_valid_database_has_no_problems(self):
        with temp_project() as root:
            (root / "include").mkdir()
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -Iinclude -c " + str(source),
            }])
            self.assertEqual(validate_database(path), [])

    def test_missing_file_is_reported(self):
        with temp_root() as root:
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(root / "missing.cpp"),
                "command": "c++ -c missing.cpp",
            }])
            problems = validate_database(path)
        self.assertTrue(any("file 不存在" in item for item in problems))

    def test_missing_include_directory_is_reported(self):
        with temp_project() as root:
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -Igone -c " + str(source),
            }])
            problems = validate_database(path)
        self.assertTrue(any("-I/-isystem 目录不存在" in item
                            for item in problems))

    def test_mojibake_command_is_reported(self):
        with temp_project() as root:
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -Iæ¡\x8cé\x9d¢ -c " + str(source),
            }])
            problems = validate_database(path)
        self.assertTrue(any("编码损坏" in item for item in problems))

    def test_invalid_json_is_reported(self):
        with temp_root() as root:
            path = write_text(root / "compile_commands.json", "not json")
            problems = validate_database(path)
        self.assertTrue(any("无法按 UTF-8 读取或解析" in item
                            for item in problems))

    def test_non_object_and_missing_file_entries_are_reported(self):
        with temp_root() as root:
            path = self._write_db(root, ["not-a-dict", {}])
            problems = validate_database(path)
        self.assertTrue(any("不是 JSON 对象" in item for item in problems))
        self.assertTrue(any("缺少 file 字段" in item for item in problems))

    def test_empty_database_is_not_a_corruption(self):
        with temp_root() as root:
            path = self._write_db(root, [])
            self.assertEqual(validate_database(path), [])

    def test_latin1_paths_in_complete_database_are_not_reported(self):
        # 合法的 latin-1 路径（单个重音字符）不能被当成乱码。
        with temp_project() as root:
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -ICafé -c " + str(source),
            }])
            problems = validate_database(path)
        self.assertFalse(any("编码损坏" in item for item in problems))

    def test_describe_db_problems_contains_actionable_hint(self):
        message = describe_db_problems(Path("/x/compile_commands.json"),
                                       ["第 1 条的 file 不存在：/x/a.cpp"])
        self.assertIn("第 1 条的 file 不存在", message)
        self.assertIn("修复建议", message)
        self.assertIn("重新生成", message)
        self.assertIn("非 ASCII", message)
        self.assertIn("make -n", message)

    def test_load_entries_returns_none_for_invalid_json(self):
        with temp_root() as root:
            path = write_text(root / "compile_commands.json", "[]x")
            self.assertIsNone(load_entries(path))

    def test_write_compile_db_round_trips_utf8(self):
        with temp_root() as root:
            path = root / "db" / "compile_commands.json"
            entries = [{"directory": "/tmp", "file": "/tmp/中文.cpp",
                        "command": "c++ -c 中文.cpp"}]
            write_database(path, entries)
            self.assertEqual(load_entries(path), entries)
            # 中文必须按 UTF-8 原样写出，而不是 \uXXXX 转义。
            self.assertIn("中文", path.read_text(encoding="utf-8"))

    def test_validate_mentions_no_missing_dir_for_quoted_path(self):
        with temp_root() as root:
            include = root / "include dir"
            include.mkdir()
            source = root / "src" / "a.cpp"
            write_text(source, "int a;\n")
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": "src/a.cpp",
                "command": 'g++ -I"include dir" -c src/a.cpp',
            }]), encoding="utf-8")
            self.assertEqual(validate_database(path), [])

    def test_entry_without_command_or_arguments_is_reported(self):
        with temp_root() as root:
            source = root / "src" / "a.cpp"
            write_text(source, "int a;\n")
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": "src/a.cpp",
            }]), encoding="utf-8")
            problems = validate_database(path)
        self.assertTrue(any("缺少 command 或非空 arguments" in item
                            for item in problems), problems)

    def test_entry_without_directory_is_reported(self):
        # D9：compile_commands 规范要求 directory 必填；entry_directory 的
        # docstring 承诺校验层会报出，不能悄悄回退到数据库所在目录。
        with temp_root() as root:
            write_text(root / "src" / "a.cpp", "int a;\n")
            path = root / "compile_commands.json"
            path.write_text(json.dumps([
                {"file": "src/a.cpp",
                 "arguments": ["g++", "-c", "src/a.cpp"]},
                {"directory": 123, "file": "src/a.cpp",
                 "arguments": ["g++", "-c", "src/a.cpp"]},
                {"directory": str(root), "file": "src/a.cpp",
                 "arguments": ["g++", "-c", "src/a.cpp"]},
            ]), encoding="utf-8")
            problems = validate_database(path)
        self.assertTrue(any("缺少 directory 字段" in item
                            for item in problems), problems)
        # 正常条目不应被误报。
        self.assertEqual(
            sum(1 for item in problems if "缺少 directory 字段" in item), 2)


class TestCompileDbBom(unittest.TestCase):
    """Windows 工具可能给 compile_commands.json 加 UTF-8 BOM（bug-hunt task-18）。"""

    def _write_bom_db(self, root):
        source = root / "src" / "a.cpp"
        write_text(source, "int a;\n")
        payload = json.dumps([{
            "directory": str(root),
            "file": "src/a.cpp",
            "arguments": ["g++", "-c", "src/a.cpp"],
        }])
        db = root / "compile_commands.json"
        db.write_bytes(b"\xef\xbb\xbf" + payload.encode("utf-8"))
        return db

    def test_load_entries_accepts_utf8_bom(self):
        with temp_root() as root:
            entries = load_entries(self._write_bom_db(root))
        self.assertEqual(len(entries), 1)

    def test_validate_compile_db_accepts_utf8_bom(self):
        with temp_root() as root:
            self.assertEqual(
                validate_database(self._write_bom_db(root)), [])

    def test_database_source_files_accepts_utf8_bom(self):
        with temp_root() as root:
            source = root / "src" / "a.cpp"
            write_text(source, "int a;\n")
            files = database_source_files(self._write_bom_db(root))
        self.assertIsNotNone(files)
        self.assertIn(source.resolve(), files)


class TestInspectDatabase(TempRootCase):
    """``inspect_database`` 的结构化校验报告。"""

    def _write_database(self, entries):
        path = self.root / "compile_commands.json"
        path.write_text(json.dumps(entries), encoding="utf-8")
        return path

    def _write_unicode_database(self, entries):
        """写根目录 compile_commands.json（保留非 ASCII 字符）。"""
        self.root.joinpath("compile_commands.json").write_text(
            json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    def test_inspect_reports_paths(self):
        include = self.root / "include"
        include.mkdir()
        (self.root / "a.cpp").write_text("int x;\n", encoding="utf-8")
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps([
            {"directory": str(self.root), "file": "a.cpp",
             "arguments": ["g++", "-I", "include", "-I", "missing_inc",
                           "-c", "a.cpp"]},
            {"directory": str(self.root), "file": "gone.cpp",
             "arguments": ["g++", "-c", "gone.cpp"]},
        ]), encoding="utf-8")
        report = inspect_database(database_path(self.root))
        self.assertTrue(report.readable)
        self.assertFalse(report.encoding_damaged)
        self.assertEqual(report.entries, 2)
        self.assertEqual(report.missing_file_count, 1)
        self.assertIn(str(self.root / "gone.cpp"), report.missing_files)
        self.assertEqual(report.missing_include_dir_count, 1)
        self.assertIn(str(self.root / "missing_inc"),
                      report.missing_include_dirs)

    def test_inspect_detects_latin1_mojibake(self):
        # 「档案」的 UTF-8 字节被按 latin-1 解码后的 mojibake（U+00E6 等）。
        mojibake = "\u00e6\u00a1\u00a3\u00e8\u00b7\u00af"
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps([{
            "directory": str(self.root),
            "file": "src/" + mojibake + ".cpp",
            "arguments": ["g++", "-c", "src/" + mojibake + ".cpp"],
        }]), encoding="utf-8")
        report = inspect_database(database)
        self.assertTrue(report.readable)
        self.assertTrue(report.encoding_damaged)

    def test_inspect_accepts_legit_accented_paths(self):
        (self.root / "café.cpp").write_text("int a;\n", encoding="utf-8")
        (self.root / "naïve ü.cpp").write_text("int b;\n", encoding="utf-8")
        self._write_unicode_database([
            {"directory": str(self.root), "file": "café.cpp",
             "arguments": ["g++", "-I", ".", "-c", "café.cpp"]},
            {"directory": str(self.root), "file": "naïve ü.cpp",
             "arguments": ["g++", "-I", ".", "-c", "naïve ü.cpp"]},
        ])
        report = inspect_database(database_path(self.root))
        self.assertTrue(report.readable)
        self.assertFalse(report.encoding_damaged)
        self.assertEqual(report.missing_file_count, 0)
        self.assertEqual(report.missing_include_dir_count, 0)

    def test_inspect_accepts_chinese_paths(self):
        directory = self.root / "中文目录"
        directory.mkdir()
        (directory / "测试.cpp").write_text("int x;\n", encoding="utf-8")
        self._write_unicode_database([
            {"directory": str(self.root), "file": "中文目录/测试.cpp",
             "arguments": ["g++", "-I", "中文目录", "-c",
                           "中文目录/测试.cpp"]},
        ])
        report = inspect_database(database_path(self.root))
        self.assertTrue(report.readable)
        self.assertFalse(report.encoding_damaged)
        self.assertEqual(report.missing_file_count, 0)

    def test_inspect_detects_mojibake_variants(self):
        mojibake_cases = [
            "cafÃ©.cpp",            # UTF-8 双字节被 latin-1 解码（C3 A9）
            "\u00e6\u00a1\u00a3.cpp",        # 连续续字节
            "\u0080bad.cpp",           # C1 控制字符
            "\ufffd.cpp",              # 解码替换字符
        ]
        for case in mojibake_cases:
            self._write_unicode_database([{
                "directory": str(self.root), "file": case,
                "arguments": ["g++", "-c", case],
            }])
            report = inspect_database(database_path(self.root))
            self.assertTrue(report.readable, case)
            self.assertTrue(report.encoding_damaged, case)

    def test_inspect_handles_invalid_database(self):
        self.assertFalse(
            inspect_database(database_path(self.root)).readable)
        database = self.root / "compile_commands.json"
        database.write_text("not json", encoding="utf-8")
        self.assertFalse(inspect_database(database).readable)
        database.write_text("{}", encoding="utf-8")
        self.assertFalse(inspect_database(database).readable)


if __name__ == "__main__":
    unittest.main()
