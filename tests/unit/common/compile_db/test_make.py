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
from tests.support.audit.project import temp_project, write_text
from tests.support.common import temp_root


def _normalized_path(value) -> str:
    """测试断言用：按平台归一化路径分隔符与大小写。

    目录条目保留 make 日志里的原始写法（POSIX ``/`` 或 Windows ``\\`` 都可能，
    见模块契约）；断言不能写死某平台的分隔符，归一化后比较，Windows 与 POSIX
    跑同一套用例。

    Args:
        value (object): 路径值（str 或 Path）。

    Returns:
        str: ``os.path.normcase(os.path.normpath(...))`` 归一化后的路径。
    """
    return os.path.normcase(os.path.normpath(str(value)))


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

    def test_english_directory_hints_track_subdirectories(self):
        with temp_project() as root:
            build_dir = root / "build"
            nested = build_dir / "sub"
            nested.mkdir(parents=True)
            entries = parse_make_dry_run(
                "make[1]: Entering directory '{0}'\n"
                "g++ -c ../../src/a.cpp\n"
                "make[1]: Leaving directory '{0}'\n".format(
                    nested.as_posix()), build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["directory"]), nested.resolve())

    def test_leaving_directory_pops_back_to_parent(self):
        """R3C-5：``Leaving`` 必须出栈，父目录编译条目不能被错标成子目录。

        真实 ``make -n -B`` 递归输出必然是
        ``Entering → 子目录编译 → Leaving → 父目录编译``；旧实现删掉
        ``Leaving`` 出栈后父目录条目仍会被标成子目录（严格口径还会丢条目），
        而既有用例只覆盖「进入后编译」，抓不到这个回归。
        """
        with temp_project() as root:
            build_dir = root / "build"
            nested = build_dir / "sub"
            nested.mkdir(parents=True)
            write_text(root / "src" / "a.cpp", "int a;\n")
            write_text(root / "src" / "b.cpp", "int b;\n")
            output = (
                "make[1]: Entering directory '{0}'\n"
                "g++ -c -o a.o ../../src/a.cpp\n"
                "make[1]: Leaving directory '{0}'\n"
                "g++ -c -o b.o ../src/b.cpp\n").format(nested.as_posix())
            entries = parse_make_dry_run(output, build_dir, root)
        self.assertEqual(len(entries), 2)
        self.assertEqual(Path(entries[0]["directory"]), nested.resolve())
        self.assertEqual(Path(entries[1]["directory"]), build_dir.resolve())
        self.assertEqual(Path(entries[1]["file"]),
                         (root / "src" / "b.cpp").resolve())

    def test_non_english_locale_directory_hints_are_parsed(self):
        # D1：中文 locale 下 make 输出「进入目录“...”/离开目录“...”」；目录
        # 跟踪不能依赖英文动词（也不能依赖具体翻译文案）。
        with temp_project() as root:
            build_dir = root / "build"
            nested = build_dir / "sub"
            nested.mkdir(parents=True)
            entries = parse_make_dry_run(
                "make[1]: \u8fdb\u5165\u76ee\u5f55\u201c{0}\u201d\n"
                "g++ -c ../../src/a.cpp\n"
                "make[1]: \u79bb\u5f00\u76ee\u5f55\u201c{0}\u201d\n".format(
                    nested.as_posix()), build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["directory"]), nested.resolve())

    def test_localized_directory_hint_with_quotes_inside_sentence(self):
        # 不依赖翻译文案：德语等 locale 把动词放在句尾，引号路径在句中；
        # 按「引号路径 + 目录栈」也能跟踪。
        with temp_project() as root:
            build_dir = root / "build"
            nested = build_dir / "sub"
            nested.mkdir(parents=True)
            entries = parse_make_dry_run(
                "make[1]: Verzeichnis \u201e{0}\u201c wird betreten\n"
                "g++ -c ../../src/a.cpp\n"
                "make[1]: Verzeichnis \u201e{0}\u201c wird verlassen\n".format(
                    nested.as_posix()), build_dir, root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["directory"]), nested.resolve())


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

    def test_loose_mode_strips_shell_redirections(self):
        # D5：宽松口径不能把 shell 重定向 token 留在 arguments 里，否则
        # clang-tidy 消费数据库时报 "no such file or directory: '2>&1'"。
        output = (
            "g++ -c -o a.o ../src/a.cpp > /dev/null 2>&1\n"
            "g++ -c -o b.o ../src/b.cpp 2> err.log\n")
        entries = parse_make_compile_commands(output, "/proj")
        self.assertEqual(entries[0]["arguments"],
                         ["g++", "-c", "-o", "a.o", "../src/a.cpp"])
        self.assertEqual(entries[1]["arguments"],
                         ["g++", "-c", "-o", "b.o", "../src/b.cpp"])

    def test_loose_mode_parses_non_english_directory_hints(self):
        # D1：非英文 locale 的目录提示也要能跟踪子目录（不依赖翻译文案）。
        output = (
            "make[1]: \u8fdb\u5165\u76ee\u5f55\u201c/proj/sub\u201d\n"
            "gcc -c -O2 sub.c\n"
            "make[1]: \u79bb\u5f00\u76ee\u5f55\u201c/proj/sub\u201d\n"
            "gcc -c -O2 top.c\n")
        entries = parse_make_compile_commands(output, "/proj")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["directory"], "/proj/sub")
        self.assertEqual(entries[1]["directory"], "/proj")

    def test_loose_mode_leaving_directory_returns_to_parent(self):
        """R3C-5：英文 ``Leaving directory`` 同样要出栈回到父目录。

        与本地化提示用例互补：C locale（调用方固定 ``LC_ALL=C``）下走英文
        正则分支，漏掉出栈会让 Leaving 之后的父目录编译条目 ``directory``
        停留在子目录。
        """
        output = (
            "make[1]: Entering directory '/proj/sub'\n"
            "gcc -c -O2 sub.c\n"
            "make[1]: Leaving directory '/proj/sub'\n"
            "gcc -c -O2 top.c\n")
        entries = parse_make_compile_commands(output, "/proj")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["directory"], "/proj/sub")
        self.assertEqual(entries[1]["directory"], "/proj")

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


class TestMakeMessageHintRobustness(unittest.TestCase):
    """R3：非英文目录提示兜底不能把带引号绝对路径的 make 警告当目录提示。"""

    def test_c_locale_clock_skew_warning_is_not_a_directory_hint(self):
        # GNU make 时钟偏移警告也带"绝对引号路径"，但它是文件不是目录；
        # 误判会让后续条目的 directory 变成该文件、严格口径丢条目。
        with temp_project() as root:
            build = root / "build"
            build.mkdir()
            write_text(build / "obj" / "foo.o", "")
            source = root / "src" / "a.cpp"
            output = (
                "make[1]: Entering directory '{0}'\n"
                "make: Warning: File '{1}' has modification time "
                "1.7e+09 s in the future\n"
                "g++ -c {2} -o a.o\n").format(
                    build.as_posix(), (build / "obj" / "foo.o").as_posix(),
                    source.as_posix())
            loose = parse_make_compile_commands(output, build)
            strict = parse_make_dry_run(output, build, root)
        self.assertEqual(len(loose), 1)
        # 日志与返回值保留原始分隔符写法，断言按平台归一化（Windows 上
        # 日志是 C:/...、build 是 C:\\...，两者是同一目录）。
        self.assertEqual(_normalized_path(loose[0]["directory"]),
                         _normalized_path(build))
        self.assertEqual(len(strict), 1)
        self.assertEqual(_normalized_path(strict[0]["directory"]),
                         _normalized_path(build))
        self.assertEqual(Path(strict[0]["file"]), source.resolve())

    def test_localized_warning_with_absolute_file_path_is_not_a_hint(self):
        # 非英文 locale 的同类警告：行内是非 ASCII 文案，靠"路径不是目录"
        # 排除（不能只靠 C-locale 文案黑名单）。
        with temp_project() as root:
            build = root / "build"
            build.mkdir()
            write_text(build / "obj" / "foo.o", "")
            source = root / "src" / "a.cpp"
            output = (
                "make[1]: \u8fdb\u5165\u76ee\u5f55\u201c{0}\u201d\n"
                "make: \u8b66\u544a\uff1a\u6587\u4ef6\u201c{1}\u201d"
                "\u7684\u4fee\u6539\u65f6\u95f4\u5728\u5c06\u6765\n"
                "g++ -c {2} -o a.o\n").format(
                    build.as_posix(), (build / "obj" / "foo.o").as_posix(),
                    source.as_posix())
            loose = parse_make_compile_commands(output, build)
        self.assertEqual(len(loose), 1)
        self.assertEqual(_normalized_path(loose[0]["directory"]),
                         _normalized_path(build))

    def test_localized_directory_hint_with_nonexistent_dirs_still_parsed(self):
        # 外部捕获日志时目录可能已不存在：非 ASCII 文案（这里靠本地化引号
        # „“）与栈顶的父子关系足以识别，不能因目录不存在而丢目录跟踪。
        output = (
            "make[1]: Verzeichnis \u201e/proj/sub\u201c wird betreten\n"
            "gcc -c -O2 sub.c\n"
            "make[1]: Verzeichnis \u201e/proj/sub\u201c wird verlassen\n"
            "gcc -c -O2 top.c\n")
        entries = parse_make_compile_commands(output, "/proj")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["directory"], "/proj/sub")
        self.assertEqual(entries[1]["directory"], "/proj")

    def test_directory_hint_path_may_contain_message_words(self):
        # 黑名单只看引号路径之外的文案：目录名含 "Error " 等子串时仍是目录提示。
        with temp_project() as root:
            build = root / "build"
            nested = build / "Error dir"
            nested.mkdir(parents=True)
            source = root / "src" / "a.cpp"
            output = (
                "make[1]: \u8fdb\u5165\u76ee\u5f55\u201c{0}\u201d\n"
                "g++ -c {1} -o a.o\n"
                "make[1]: \u79bb\u5f00\u76ee\u5f55\u201c{0}\u201d\n").format(
                    nested.as_posix(), source.as_posix())
            strict = parse_make_dry_run(output, build, root)
        self.assertEqual(len(strict), 1)
        self.assertEqual(Path(strict[0]["directory"]), nested.resolve())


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


class TestWindowsSpacePathRecovery(unittest.TestCase):
    """Windows：``make -n`` 输出的含空格路径（如 ``Program Files``）还原。

    Windows 的 make 不会给 recipe 里的路径加引号；项目/构建目录含空格时
    ``cd D:\\Program Files\\...\\sub``、``g++ -c D:\\Program Files\\...\\a.cpp``
    会被空白切成多段。解析器必须按 ``cd`` 只接受一个目标、以及"多段拼起来
    恰好是真实存在的翻译单元"这两条把路径还原，否则 win11 上严格口径 0 条目、
    ``cd`` 前缀只拿到 ``D:\\Program``。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # 根目录与子目录都带空格，模拟 win11 上 gettempdir() 落在
        # "Program Files" 下：源文件路径与构建目录同样会被空白切开。
        self.root = Path(self._tmp.name) / "proj dir"
        self.build = self.root / "Program Files" / "build"
        self.nested = self.build / "sub"
        self.nested.mkdir(parents=True)
        (self.root / "src").mkdir(parents=True)
        self.source = self.root / "src" / "a.cpp"
        self.source.write_text("int a;\n", encoding="utf-8")

    def _windows(self):
        """让解析器走 Windows 语义（真机与 POSIX 模拟同一套用例）。"""
        return mock.patch.object(host, "is_windows", return_value=True)

    def test_windows_cd_target_rejoins_space_split_path(self):
        """``cd`` 只接受一个目标：被空白拆开的 token 必须拼回完整目录。"""
        with self._windows():
            tokens = _recipe_tokens(
                "cd /d {0} && g++ -c -o a.o a.cpp".format(self.nested))
            segments = compile_db_make._split_segments(tokens)
            directory = compile_db_make._apply_cd(segments[0], str(self.build))
        self.assertEqual(os.path.normpath(str(self.nested)), directory)

    def test_strict_parse_recovers_space_split_cd_and_source(self):
        """严格口径：含空格的 cd 前缀与源文件都要还原成 1 条有效条目。"""
        output = "cd {0} && g++ -c {1} -o a.o\n".format(
            self.nested, self.source)
        with self._windows():
            entries = parse_make_dry_run(output, self.build, self.root)
        self.assertEqual(1, len(entries))
        self.assertEqual(
            self.nested.resolve(), Path(entries[0]["directory"]).resolve())
        self.assertEqual(
            self.source.resolve(), Path(entries[0]["file"]).resolve())

    def test_strict_parse_recovers_space_split_source_under_directory_hint(self):
        """严格口径：目录提示跟踪正确时，含空格源文件同样要能还原。"""
        output = ("make[1]: Entering directory '{0}'\n"
                  "g++ -c {1} -o a.o\n").format(self.build, self.source)
        with self._windows():
            entries = parse_make_dry_run(output, self.build, self.root)
        self.assertEqual(1, len(entries))
        self.assertEqual(
            self.source.resolve(), Path(entries[0]["file"]).resolve())
        self.assertEqual(
            self.build.resolve(), Path(entries[0]["directory"]).resolve())

    def test_loose_parse_recovers_space_split_cd_target(self):
        """宽松口径：``cd`` 目标目录不能只取空白切分后的第一段。"""
        output = "cd {0} && g++ -c -o a.o a.cpp\n".format(self.nested)
        with self._windows():
            entries = parse_make_compile_commands(output, self.build)
        self.assertEqual(1, len(entries))
        self.assertEqual(os.path.normpath(str(self.nested)),
                         entries[0]["directory"])

    def test_posix_cd_keeps_single_token_semantics(self):
        """POSIX 行为不变：``cd`` 目标仍按 shell 语义取单个 token。"""
        with mock.patch.object(host, "is_windows", return_value=False):
            self.assertEqual("build", compile_db_make._cwd_target(
                ["cd", "build", "extra"]))
