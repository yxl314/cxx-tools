# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 的 ``make -n -B`` 解析用例。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.common import host
from cxx_tools.common.compile_db.make import (parse_make_compile_commands,
                                              parse_make_dry_run)
from cxx_tools.common.compile_db import make as compile_db_make
from cxx_tools.common.compile_db.make import (_compile_command_tokens,
                                              _recipe_tokens)
from tests.support.audit.project import temp_project
from tests.support.common import temp_root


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
        with mock.patch.object(host, "is_windows", return_value=True):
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
        with mock.patch.object(host, "is_windows", return_value=True), \
                mock.patch.object(compile_db_make, "is_absolute_path",
                                  side_effect=lambda value: ":" in value):
            entries = parse_make_compile_commands(
                output, "C:\\build")
        self.assertEqual(entries[0]["arguments"],
                         ["g++", "-c", "-IC:\\Qt\\include", "-o",
                          "out\\a.o", "src\\a.cpp"])
        self.assertEqual(entries[1]["directory"], "C:\\build\\sub")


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
        with temp_root() as root:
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


if __name__ == "__main__":
    unittest.main()
