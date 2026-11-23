# -*- coding: utf-8 -*-
"""``cxx_tools.audit.compile_db`` 的单元测试（纯读写/解析，不执行命令）。"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.compile_db import (check_staleness, describe_db_problems,
                                  entry_arguments, entry_include_dirs,
                                  format_staleness, load_entries,
                                  looks_like_mojibake, parse_make_dry_run,
                                  project_input_files, validate_compile_db,
                                  write_compile_db)
from cxx_tools.audit.compile_db import _compile_command_tokens, _recipe_tokens
from tests.support.audit.project import (load_config_text, prepare_project,
                                   write_text)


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


class TestValidateCompileDb(unittest.TestCase):
    """数据库健全性校验。"""

    def _write_db(self, root: Path, entries) -> Path:
        """写出编译数据库并返回路径。"""
        path = root / "compile_commands.json"
        write_text(path, json.dumps(entries, ensure_ascii=False))
        return path

    def test_valid_database_has_no_problems(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            (root / "include").mkdir()
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -Iinclude -c " + str(source),
            }])
            self.assertEqual(validate_compile_db(path), [])

    def test_missing_file_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(root / "missing.cpp"),
                "command": "c++ -c missing.cpp",
            }])
            problems = validate_compile_db(path)
        self.assertTrue(any("file 不存在" in item for item in problems))

    def test_missing_include_directory_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -Igone -c " + str(source),
            }])
            problems = validate_compile_db(path)
        self.assertTrue(any("-I/-isystem 目录不存在" in item
                            for item in problems))

    def test_mojibake_command_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -Iæ¡\x8cé\x9d¢ -c " + str(source),
            }])
            problems = validate_compile_db(path)
        self.assertTrue(any("编码损坏" in item for item in problems))

    def test_invalid_json_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_text(Path(tmp) / "compile_commands.json", "not json")
            problems = validate_compile_db(path)
        self.assertTrue(any("无法按 UTF-8 读取或解析" in item
                            for item in problems))

    def test_non_object_and_missing_file_entries_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_db(root, ["not-a-dict", {}])
            problems = validate_compile_db(path)
        self.assertTrue(any("不是 JSON 对象" in item for item in problems))
        self.assertTrue(any("缺少 file 字段" in item for item in problems))

    def test_empty_database_is_not_a_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_db(Path(tmp), [])
            self.assertEqual(validate_compile_db(path), [])

    def test_latin1_paths_in_complete_database_are_not_reported(self):
        # 合法的 latin-1 路径（单个重音字符）不能被当成乱码。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            source = root / "src" / "a.cpp"
            path = self._write_db(root, [{
                "directory": str(root),
                "file": str(source),
                "command": "c++ -ICafé -c " + str(source),
            }])
            problems = validate_compile_db(path)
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
        with tempfile.TemporaryDirectory() as tmp:
            path = write_text(Path(tmp) / "compile_commands.json", "[]x")
            self.assertIsNone(load_entries(path))

    def test_write_compile_db_round_trips_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "db" / "compile_commands.json"
            entries = [{"directory": "/tmp", "file": "/tmp/中文.cpp",
                        "command": "c++ -c 中文.cpp"}]
            write_compile_db(path, entries)
            self.assertEqual(load_entries(path), entries)
            # 中文必须按 UTF-8 原样写出，而不是 \uXXXX 转义。
            self.assertIn("中文", path.read_text(encoding="utf-8"))


class TestParseMakeDryRun(unittest.TestCase):
    """make -n -B 日志的 UTF-8 原生解析。"""

    def test_simple_compile_command_is_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -I../include -c -o a.o ../src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(Path(entry["file"]), (root / "src" / "a.cpp").resolve())
        self.assertEqual(Path(entry["directory"]), build_dir.resolve())
        self.assertEqual(entry["output"], "a.o")
        self.assertEqual(entry["arguments"][0], "g++")

    def test_cd_prefix_sets_entry_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            nested = build_dir / "sub"
            nested.mkdir(parents=True)
            # 用 POSIX 形式嵌入日志：shlex 在 posix 模式下会把反斜杠当转义符。
            entries = parse_make_dry_run(
                "cd {0} && g++ -c {1}\n".format(
                    nested.as_posix(),
                    (root / "src" / "a.cpp").as_posix()), build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["directory"]), nested.resolve())

    def test_line_continuation_is_joined(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c -o a.o \\\n ../src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertIn("../src/a.cpp", entries[0]["arguments"])

    def test_non_compiler_recipes_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "moc -o moc_a.cpp ../src/a.h\n"
                "rm -f a.o\n", build_dir, root)
        self.assertEqual(entries, [])

    def test_generated_sources_that_do_not_exist_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c -o moc_a.o moc_a.cpp\n", build_dir, root)
        self.assertEqual(entries, [])

    def test_ccache_wrapper_is_treated_as_compiler(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "ccache g++ -c ../src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["arguments"][0], "g++")

    def test_duplicate_commands_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c ../src/a.cpp\ng++ -c ../src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)

    def test_trailing_shell_operators_are_stripped(self):
        # make 干跑日志里编译命令后可能跟 &&/; 等 shell 控制符，不能进 argv。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c ../src/a.cpp && echo done\n", build_dir, root)
        self.assertEqual(entries[0]["arguments"], ["g++", "-c", "../src/a.cpp"])

    def test_shell_redirection_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c ../src/a.cpp > /dev/null 2>&1\n", build_dir, root)
        self.assertEqual(entries[0]["arguments"], ["g++", "-c", "../src/a.cpp"])

    def test_recipe_prefixes_are_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "@g++ -c ../src/a.cpp\n", build_dir, root)
        self.assertEqual(entries[0]["arguments"], ["g++", "-c", "../src/a.cpp"])

    def test_relative_source_can_resolve_against_project_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["file"]),
                         (root / "src" / "a.cpp").resolve())


class TestStaleness(unittest.TestCase):
    """编译数据库与项目文件的新鲜度比对。"""

    def _config(self, root: Path):
        """加载最小 CMake 工程配置。"""
        prepare_project(root)
        return load_config_text(
            root, '[project]\nname = "demo"\nroot = "."\n'
                  'build_system = "cmake"\nsources = ["src"]\n'
                  '[tidy]\nenabled = false\n')

    def test_project_input_files_include_build_entry_and_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            files = {path.resolve() for path in project_input_files(cfg)}
        self.assertIn((root / "CMakeLists.txt").resolve(), files)
        self.assertIn((root / "src" / "a.cpp").resolve(), files)

    def test_project_input_files_skip_build_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            generated = root / "build" / "audit" / "CMakeLists.txt"
            write_text(generated, "project(generated)\n")
            files = {path.resolve() for path in project_input_files(cfg)}
        self.assertNotIn(generated.resolve(), files)

    def test_stale_database_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            old = db.stat().st_mtime - 1000
            os.utime(db, (old, old))
            info = check_staleness(db, cfg)
        self.assertTrue(info.stale)
        self.assertIsNotNone(info.newest_path)
        self.assertIsNotNone(info.newest_mtime)

    def test_fresh_database_is_not_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            future = db.stat().st_mtime + 1000
            os.utime(db, (future, future))
            info = check_staleness(db, cfg)
        self.assertFalse(info.stale)

    def test_missing_database_is_not_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            info = check_staleness(root / "missing.json", cfg)
        self.assertFalse(info.stale)
        self.assertIsNone(info.db_mtime)

    def test_format_staleness_mentions_paths_and_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            old = db.stat().st_mtime - 1000
            os.utime(db, (old, old))
            info = check_staleness(db, cfg)
            message = format_staleness(info, db)
        self.assertIn("可能过期", message)
        self.assertIn(str(db), message)
        self.assertIn("项目文件", message)



class TestRecipeTokenizationPlatform(unittest.TestCase):
    """make -n recipe 分词按平台规则（bug-hunt task-18，Windows 反斜杠吃字符）。"""

    def test_windows_backslash_paths_are_preserved(self):
        with mock.patch("cxx_tools.audit.compile_db.host.is_windows",
                        return_value=True):
            tokens = _recipe_tokens(
                r"g++ -c -o obj\main.o -I C:\Qt\include C:\proj\src\main.cpp")
        self.assertEqual(tokens, [
            "g++", "-c", "-o", r"obj\main.o", "-I", r"C:\Qt\include",
            r"C:\proj\src\main.cpp"])

    def test_windows_quoted_paths_with_spaces(self):
        with mock.patch("cxx_tools.audit.compile_db.host.is_windows",
                        return_value=True):
            tokens = _recipe_tokens(
                'g++ -c -I"C:\\Program Files\\Qt" "C:\\src dir\\a.cpp"')
        self.assertIn(r"-IC:\Program Files\Qt", tokens)
        self.assertIn(r"C:\src dir\a.cpp", tokens)

    def test_posix_recipe_still_uses_shell_escaping(self):
        with mock.patch("cxx_tools.audit.compile_db.host.is_windows",
                        return_value=False):
            tokens = _recipe_tokens(r"g++ -c -I/path\ with\ space a.cpp")
        self.assertIn("-I/path with space", tokens)

    def test_cd_prefix_with_windows_drive_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "build").mkdir()
            (root / "src").mkdir()
            (root / "src" / "a.cpp").write_text("int a;\n", encoding="utf-8")
            # make 在项目根运行；配方里的 cd 前缀再切到 build 子目录。
            entries = parse_make_dry_run(
                "cd /d build && g++ -c ../src/a.cpp\n", root, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["file"]),
                         (root / "src" / "a.cpp").resolve())

    def test_shell_operator_still_truncates_command(self):
        tokens = _recipe_tokens("g++ -c a.cpp && echo done")
        self.assertEqual(_compile_command_tokens(tokens),
                         ["g++", "-c", "a.cpp"])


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
        with tempfile.TemporaryDirectory() as tmp:
            entries = load_entries(self._write_bom_db(Path(tmp)))
        self.assertEqual(len(entries), 1)

    def test_validate_compile_db_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                validate_compile_db(self._write_bom_db(Path(tmp))), [])

if __name__ == "__main__":
    unittest.main()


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
        with mock.patch("cxx_tools.audit.compile_db.host.is_windows",
                        return_value=True):
            arguments = entry_arguments({
                "command": 'cl /I C:\\Program Files\\Qt\\include a.cpp',
            })
        self.assertEqual(arguments, [
            "cl", "/I", "C:\\Program", "Files\\Qt\\include", "a.cpp"])

    def test_validate_mentions_no_missing_dir_for_quoted_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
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
            self.assertEqual(validate_compile_db(path), [])


class TestMissingArgumentsUnsupported(unittest.TestCase):
    """缺少 command/arguments 的数据库条目按结构问题报出（bug-hunt 2026-11-21）。"""

    def test_entry_without_command_or_arguments_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src" / "a.cpp"
            write_text(source, "int a;\n")
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": "src/a.cpp",
            }]), encoding="utf-8")
            problems = validate_compile_db(path)
        self.assertTrue(any("缺少 command 或非空 arguments" in item
                            for item in problems), problems)

    def test_empty_arguments_falls_back_to_command(self):
        self.assertEqual(
            entry_arguments({"arguments": [],
                             "command": "c++ -c a.cpp"}),
            ["c++", "-c", "a.cpp"])
