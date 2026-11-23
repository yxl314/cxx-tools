# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 的单元测试（纯读写/解析，不执行命令）。

audit 与 standardize 两个工具的编译数据库用例都集中在这里：真正通用的
逻辑只有一份实现，用例也不必按工具重复两遍。
"""

import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from cxx_tools.common import compile_db as common_compile_db
from cxx_tools.common.compile_db import (TIDY_TARGET_ARGUMENT,
                                         _compile_command_tokens,
                                         _recipe_tokens, check_staleness,
                                         database_path, database_source_files,
                                         describe_db_problems,
                                         entry_arguments, entry_include_dirs,
                                         format_staleness, inspect_database,
                                         is_pch_include, load_entries,
                                         looks_like_mojibake,
                                         parse_make_compile_commands,
                                         parse_make_dry_run,
                                         tidy_target_arguments,
                                         validate_database, write_database)
from tests.support.audit.project import temp_project, write_text
from tests.support.ci.fakes import FakeWindowsHost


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
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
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
        with tempfile.TemporaryDirectory() as tmp:
            path = write_text(Path(tmp) / "compile_commands.json", "not json")
            problems = validate_database(path)
        self.assertTrue(any("无法按 UTF-8 读取或解析" in item
                            for item in problems))

    def test_non_object_and_missing_file_entries_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_db(root, ["not-a-dict", {}])
            problems = validate_database(path)
        self.assertTrue(any("不是 JSON 对象" in item for item in problems))
        self.assertTrue(any("缺少 file 字段" in item for item in problems))

    def test_empty_database_is_not_a_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_db(Path(tmp), [])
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
        with tempfile.TemporaryDirectory() as tmp:
            path = write_text(Path(tmp) / "compile_commands.json", "[]x")
            self.assertIsNone(load_entries(path))

    def test_write_compile_db_round_trips_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "db" / "compile_commands.json"
            entries = [{"directory": "/tmp", "file": "/tmp/中文.cpp",
                        "command": "c++ -c 中文.cpp"}]
            write_database(path, entries)
            self.assertEqual(load_entries(path), entries)
            # 中文必须按 UTF-8 原样写出，而不是 \uXXXX 转义。
            self.assertIn("中文", path.read_text(encoding="utf-8"))


class TestParseMakeDryRun(unittest.TestCase):
    """make -n -B 日志的 UTF-8 原生解析（严格口径，输出真实文件）。"""

    def test_simple_compile_command_is_parsed(self):
        with temp_project() as root:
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
        with temp_project() as root:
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
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c -o a.o \\\n ../src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertIn("../src/a.cpp", entries[0]["arguments"])

    def test_non_compiler_recipes_are_skipped(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "moc -o moc_a.cpp ../src/a.h\n"
                "rm -f a.o\n", build_dir, root)
        self.assertEqual(entries, [])

    def test_generated_sources_that_do_not_exist_are_skipped(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c -o moc_a.o moc_a.cpp\n", build_dir, root)
        self.assertEqual(entries, [])

    def test_ccache_wrapper_is_treated_as_compiler(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "ccache g++ -c ../src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["arguments"][0], "g++")

    def test_duplicate_commands_are_deduplicated(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c ../src/a.cpp\ng++ -c ../src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)

    def test_trailing_shell_operators_are_stripped(self):
        # make 干跑日志里编译命令后可能跟 &&/; 等 shell 控制符，不能进 argv。
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c ../src/a.cpp && echo done\n", build_dir, root)
        self.assertEqual(entries[0]["arguments"], ["g++", "-c", "../src/a.cpp"])

    def test_shell_redirection_is_stripped(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c ../src/a.cpp > /dev/null 2>&1\n", build_dir, root)
        self.assertEqual(entries[0]["arguments"], ["g++", "-c", "../src/a.cpp"])

    def test_recipe_prefixes_are_stripped(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "@g++ -c ../src/a.cpp\n", build_dir, root)
        self.assertEqual(entries[0]["arguments"], ["g++", "-c", "../src/a.cpp"])

    def test_relative_source_can_resolve_against_project_root(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            entries = parse_make_dry_run(
                "g++ -c src/a.cpp\n", build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["file"]),
                         (root / "src" / "a.cpp").resolve())


class TestParseMakeCompileCommands(unittest.TestCase):
    """make -n -B 日志的宽松口径解析（保留命令行原始源文件写法）。"""

    def test_parse_make_dry_run_extracts_compile_commands(self):
        output = (
            "echo compiling main.o && g++ -c -I. -o main.o main.cpp\n"
            "g++ -o app main.o -lm\n"
            "g++ -c \\\n"
            "  -o cont.o cont.cpp\n"
            "make[1]: Entering directory '/proj/sub'\n"
            "gcc -c -O2 sub.c\n"
            "make[1]: Leaving directory '/proj/sub'\n")
        entries = parse_make_compile_commands(output, "/proj")
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0]["file"], "main.cpp")
        self.assertEqual(entries[0]["directory"], "/proj")
        self.assertEqual(entries[1]["file"], "cont.cpp")
        self.assertEqual(entries[2]["file"], "sub.c")
        self.assertEqual(entries[2]["directory"], "/proj/sub")

    def test_parse_make_dry_run_handles_cd_prefix(self):
        # make -n 会把 cd <目录> && g++ ... 原样打印：编译命令的实际 cwd 是
        # cd 后的目录；cd 作用域仅限当前 recipe 行。用平台绝对路径构造，
        # POSIX 与 Windows 各自覆盖自己的路径归一化行为。
        base = os.path.abspath(os.path.join(tempfile.gettempdir(),
                                            "cxx-ci-build-root"))
        sub = os.path.join(base, "sub")
        output = (
            "cd {0} && g++ -c -o a.o ../../src/a.cpp\n"
            "cd rel && g++ -c -o b.o b.cpp\n"
            "g++ -c -o c.o c.cpp\n").format(sub)
        entries = parse_make_compile_commands(output, base)
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0]["directory"], os.path.normpath(sub))
        self.assertEqual(entries[0]["file"], "../../src/a.cpp")
        self.assertEqual(entries[1]["directory"],
                         os.path.normpath(os.path.join(base, "rel")))
        self.assertEqual(entries[2]["directory"], base)
        if os.name == "nt":
            # Windows 形态：make 可能打印正斜杠或反斜杠的盘符路径。
            windows_base = "C:/build"
            windows_sub = "C:/build/sub"
            win = parse_make_compile_commands(
                "cd {0} && g++ -c -o a.o a.cpp\n".format(windows_sub),
                windows_base)
            self.assertEqual(win[0]["directory"],
                             os.path.normpath(windows_sub))
            windows_backslash = "C:\\build\\sub2"
            win2 = parse_make_compile_commands(
                "cd {0} && g++ -c -o b.o b.cpp\n".format(
                    windows_backslash), "C:\\build")
            self.assertEqual(win2[0]["directory"],
                             os.path.normpath(windows_backslash))

    def test_parse_make_dry_run_handles_windows_quoted_paths(self):
        # Windows 上 make（MinGW/MSYS2）会把含空格的路径用引号括起来，引号
        # 还可能出现在 -I 之后；shlex 的 posix=False 会拆错/保留引号。
        output = ('g++ -c -I"C:/Program Files/Qt/include" '
                  '-I"c:/Qt/5.6.3/mingw/include" -o "out dir/a.o" '
                  '"src dir/a.cpp"\n')
        with mock.patch.object(common_compile_db.host, "is_windows",
                               return_value=True):
            entries = parse_make_compile_commands(output, "C:/build")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["file"], "src dir/a.cpp")
        self.assertEqual(entries[0]["arguments"], [
            "g++", "-c",
            "-IC:/Program Files/Qt/include",
            "-Ic:/Qt/5.6.3/mingw/include",
            "-o", "out dir/a.o", "src dir/a.cpp"])

    def test_parse_make_dry_run_windows_keeps_backslash_paths(self):
        output = ("g++ -c -IC:\\Qt\\include -o out\\a.o src\\a.cpp\n"
                  "cd C:\\build\\sub && g++ -c -o b.o b.cpp\n")
        with mock.patch.object(common_compile_db.host, "is_windows",
                               return_value=True), \
                mock.patch.object(common_compile_db, "is_absolute_path",
                                  side_effect=lambda value: ":" in value):
            entries = parse_make_compile_commands(
                output, "C:\\build")
        self.assertEqual(entries[0]["arguments"],
                         ["g++", "-c", "-IC:\\Qt\\include", "-o",
                          "out\\a.o", "src\\a.cpp"])
        self.assertEqual(entries[1]["directory"], "C:\\build\\sub")


class TestStaleness(unittest.TestCase):
    """编译数据库与项目文件的新鲜度比对。"""

    def test_stale_database_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            old = db.stat().st_mtime - 1000
            os.utime(db, (old, old))
            source = write_text(root / "a.cpp", "int a;\n")
            info = check_staleness(db, [source])
        self.assertTrue(info.stale)
        self.assertEqual(info.newest_path, source)
        self.assertIsNotNone(info.newest_mtime)

    def test_fresh_database_is_not_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            source = write_text(root / "a.cpp", "int a;\n")
            future = db.stat().st_mtime + 1000
            os.utime(db, (future, future))
            info = check_staleness(db, [source])
        self.assertFalse(info.stale)

    def test_missing_database_is_not_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            info = check_staleness(root / "missing.json", [])
        self.assertFalse(info.stale)
        self.assertIsNone(info.db_mtime)

    def test_format_staleness_mentions_paths_and_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            old = db.stat().st_mtime - 1000
            os.utime(db, (old, old))
            source = write_text(root / "a.cpp", "int a;\n")
            info = check_staleness(db, [source])
            message = format_staleness(info, db)
        self.assertIn("可能过期", message)
        self.assertIn(str(db), message)
        self.assertIn("项目文件", message)


class TestRecipeTokenizationPlatform(unittest.TestCase):
    """make -n recipe 分词按平台规则（bug-hunt task-18，Windows 反斜杠吃字符）。"""

    def test_windows_backslash_paths_are_preserved(self):
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=True):
            tokens = _recipe_tokens(
                r"g++ -c -o obj\main.o -I C:\Qt\include C:\proj\src\main.cpp")
        self.assertEqual(tokens, [
            "g++", "-c", "-o", r"obj\main.o", "-I", r"C:\Qt\include",
            r"C:\proj\src\main.cpp"])

    def test_windows_quoted_paths_with_spaces(self):
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=True):
            tokens = _recipe_tokens(
                'g++ -c -I"C:\\Program Files\\Qt" "C:\\src dir\\a.cpp"')
        self.assertIn(r"-IC:\Program Files\Qt", tokens)
        self.assertIn(r"C:\src dir\a.cpp", tokens)

    def test_posix_recipe_still_uses_shell_escaping(self):
        with mock.patch("cxx_tools.common.host.is_windows",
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
                validate_database(self._write_bom_db(Path(tmp))), [])

    def test_database_source_files_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src" / "a.cpp"
            write_text(source, "int a;\n")
            files = database_source_files(self._write_bom_db(root))
        self.assertIsNotNone(files)
        self.assertIn(source.resolve(), files)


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
        with mock.patch("cxx_tools.common.host.is_windows",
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
            self.assertEqual(validate_database(path), [])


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
            problems = validate_database(path)
        self.assertTrue(any("缺少 command 或非空 arguments" in item
                            for item in problems), problems)

    def test_empty_arguments_falls_back_to_command(self):
        self.assertEqual(
            entry_arguments({"arguments": [],
                             "command": "c++ -c a.cpp"}),
            ["c++", "-c", "a.cpp"])


class TestPchIncludeDetection(unittest.TestCase):
    """qmake / win32-g++ PCH ``-include`` 的保守判定。"""

    def test_value_with_gch_or_pch_suffix_is_pch(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertTrue(is_pch_include("prebuilt.gch", "", directory))
            self.assertTrue(is_pch_include("prebuilt.pch", "demo", directory))

    def test_win32_gch_sibling_marks_header_as_pch(self):
        # 实测评测形态：release/pch.h 是真实源文件，release/pch.h.gch 是 PCH。
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_text(directory / "release" / "pch.h", "#include <cstdio>\n")
            write_text(directory / "release" / "pch.h.gch", "fake-gch")
            self.assertTrue(is_pch_include(
                "release/pch.h", "demo", directory))
            self.assertTrue(is_pch_include(
                str(directory / "release" / "pch.h"), "demo", directory))

    def test_bare_pch_header_with_sibling_gch_is_pch(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_text(directory / "pch.h", "#include <cstdio>\n")
            write_text(directory / "pch.h.gch", "fake-gch")
            self.assertTrue(is_pch_include("pch.h", "demo", directory))

    def test_posix_target_gch_directory_is_pch(self):
        # POSIX qmake：<TARGET>.gch 可能是目录；同名可执行文件不能让它被保留。
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "demo.gch").mkdir()
            write_text(directory / "demo", "fake-binary")
            self.assertTrue(is_pch_include("demo", "demo", directory))

    def test_real_header_without_gch_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_text(directory / "extra.h", "// real header\n")
            self.assertFalse(is_pch_include("extra.h", "demo", directory))

    def test_missing_normal_header_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(
                is_pch_include("later.h", "demo", Path(tmp)))

    def test_missing_pch_like_name_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertTrue(
                is_pch_include("precompiled.h", "", directory))
            self.assertTrue(is_pch_include("stdafx.h", "demo", directory))

    def test_missing_bare_target_name_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertTrue(is_pch_include("demo", "demo", directory))
            self.assertFalse(is_pch_include("other", "demo", directory))
            # 未配置 target 时保留宽松判定（裸名视为 PCH）。
            self.assertTrue(is_pch_include("other", "", directory))


class TestTidyTargetArguments(unittest.TestCase):
    """Windows 上给 clang-tidy 追加 GNU target 的选择规则。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_database(self, entries):
        path = self.root / "compile_commands.json"
        path.write_text(json.dumps(entries), encoding="utf-8")
        return str(self.root)

    def test_tidy_target_arguments_posix_is_empty(self):
        directory = self._write_database([{
            "directory": "/build", "file": "src/a.cpp",
            "arguments": ["g++", "-c", "src/a.cpp"]}])
        with FakeWindowsHost(common_compile_db.host, False):
            self.assertEqual(tidy_target_arguments(directory, []), [])

    def test_tidy_target_arguments_handles_quoted_compiler_paths(self):
        # command 字符串形态下编译器路径可能带引号/空格（MSVC 常见）：
        # "cl.exe" 必须识别为 MSVC 而不追加 GNU target；带引号的 clang++
        # 仍按 GNU 处理。分词失败会把 cl 误判成未知编译器。
        directory = self._write_database([{
            "directory": str(self.root), "file": "a.cpp",
            "command": '"C:/Program Files/MSVC/bin/cl.exe" /c a.cpp'}])
        with FakeWindowsHost(common_compile_db.host, True):
            self.assertEqual(tidy_target_arguments(directory, []), [])
        directory = self._write_database([{
            "directory": str(self.root), "file": "a.cpp",
            "command": '"C:/Program Files/LLVM/bin/clang++.exe" -c a.cpp'}])
        with FakeWindowsHost(common_compile_db.host, True):
            self.assertEqual(tidy_target_arguments(directory, []),
                             [TIDY_TARGET_ARGUMENT])

    def test_tidy_target_arguments_selection(self):
        directory = str(self.root)
        with FakeWindowsHost(common_compile_db.host, False):
            self.assertEqual(tidy_target_arguments(directory, []), [])
        with FakeWindowsHost(common_compile_db.host, True):
            self.assertEqual(tidy_target_arguments(None, []), [])
            self.assertEqual(
                tidy_target_arguments(
                    directory, ["--extra-arg=--target=x"]), [])
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps([
            {"arguments": ["cl", "/c", "a.cpp"]}]), encoding="utf-8")
        with FakeWindowsHost(common_compile_db.host, True):
            self.assertEqual(tidy_target_arguments(directory, []), [])
        database.write_text(json.dumps([
            {"arguments": ["g++", "-std=c++17", "-c", "a.cpp"]}]),
            encoding="utf-8")
        with FakeWindowsHost(common_compile_db.host, True):
            self.assertEqual(tidy_target_arguments(directory, []),
                             [TIDY_TARGET_ARGUMENT])
        database.unlink()
        with FakeWindowsHost(common_compile_db.host, True):
            self.assertEqual(tidy_target_arguments(directory, []),
                             [TIDY_TARGET_ARGUMENT])


class TestInspectDatabase(unittest.TestCase):
    """``inspect_database`` 的结构化校验报告。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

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
