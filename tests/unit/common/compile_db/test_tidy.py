# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 的 clang-tidy 清洗与目标参数用例。"""

import json
import unittest

from cxx_tools.common import host
from cxx_tools.common.compile_db.constants import (MINGW_I686_TARGET,
                                                   MINGW_X86_64_TARGET)
from cxx_tools.common.compile_db.tidy import (clean_arguments,
                                              clean_database_entries,
                                              database_compiler, is_gcc_only,
                                              is_mingw_compiler,
                                              is_pch_include, mingw_target,
                                              mingw_toolchain_root,
                                              tidy_target_arguments)
from tests.support.audit.project import write_text
from tests.support.common import TempRootCase, temp_root
from tests.support.ci.fakes import FakeWindowsHost


class TestPchIncludeDetection(unittest.TestCase):
    """qmake / win32-g++ PCH ``-include`` 的保守判定。"""

    def test_value_with_gch_or_pch_suffix_is_pch(self):
        with temp_root() as directory:
            self.assertTrue(is_pch_include("prebuilt.gch", "", directory))
            self.assertTrue(is_pch_include("prebuilt.pch", "demo", directory))

    def test_win32_gch_sibling_marks_header_as_pch(self):
        # 实测评测形态：release/pch.h 是真实源文件，release/pch.h.gch 是 PCH。
        with temp_root() as directory:
            write_text(directory / "release" / "pch.h", "#include <cstdio>\n")
            write_text(directory / "release" / "pch.h.gch", "fake-gch")
            self.assertTrue(is_pch_include(
                "release/pch.h", "demo", directory))
            self.assertTrue(is_pch_include(
                str(directory / "release" / "pch.h"), "demo", directory))

    def test_bare_pch_header_with_sibling_gch_is_pch(self):
        with temp_root() as directory:
            write_text(directory / "pch.h", "#include <cstdio>\n")
            write_text(directory / "pch.h.gch", "fake-gch")
            self.assertTrue(is_pch_include("pch.h", "demo", directory))

    def test_posix_target_gch_directory_is_pch(self):
        # POSIX qmake：<TARGET>.gch 可能是目录；同名可执行文件不能让它被保留。
        with temp_root() as directory:
            (directory / "demo.gch").mkdir()
            write_text(directory / "demo", "fake-binary")
            self.assertTrue(is_pch_include("demo", "demo", directory))

    def test_real_header_without_gch_is_kept(self):
        with temp_root() as directory:
            write_text(directory / "extra.h", "// real header\n")
            self.assertFalse(is_pch_include("extra.h", "demo", directory))

    def test_missing_normal_header_is_kept(self):
        with temp_root() as root:
            self.assertFalse(
                is_pch_include("later.h", "demo", root))

    def test_missing_pch_like_name_is_stripped(self):
        with temp_root() as directory:
            self.assertTrue(
                is_pch_include("precompiled.h", "", directory))
            self.assertTrue(is_pch_include("stdafx.h", "demo", directory))

    def test_missing_bare_target_name_is_stripped(self):
        with temp_root() as directory:
            self.assertTrue(is_pch_include("demo", "demo", directory))
            self.assertFalse(is_pch_include("other", "demo", directory))
            # 未配置 target 时保留宽松判定（裸名视为 PCH）。
            self.assertTrue(is_pch_include("other", "", directory))

    def test_uppercase_pch_suffix_is_case_sensitive_on_posix(self):
        # D16：POSIX 文件系统大小写敏感，项目真实头文件 MYHEADER.PCH 不能
        # 因为后缀大写被当 PCH 剔除；Windows 上仍按大小写不敏感处理。
        with temp_root() as directory:
            write_text(directory / "MYHEADER.PCH", "// real header\n")
            write_text(directory / "MYGCH.GCH", "// real header\n")
            with FakeWindowsHost(host, False):
                self.assertFalse(is_pch_include(
                    "MYHEADER.PCH", "demo", directory))
                self.assertFalse(is_pch_include(
                    "MYGCH.GCH", "demo", directory))
            with FakeWindowsHost(host, True):
                self.assertTrue(is_pch_include(
                    "MYHEADER.PCH", "demo", directory))
                self.assertTrue(is_pch_include(
                    "MYGCH.GCH", "demo", directory))


    def test_target_name_comparison_follows_filesystem_case_semantics(self):
        """H5：POSIX 上 target ``game`` 不能把真实头文件 ``Game`` 当 PCH。

        POSIX 文件系统大小写敏感：``Game`` 是真实存在的头文件，第 4 步
        「真实存在即保留」不能被第 3 步大小写不敏感的 TARGET 比较抢先。
        Windows 上仍按大小写不敏感处理（qmake 裸 TARGET 形态判定）。
        """
        with temp_root() as directory:
            write_text(directory / "Game", "// real header\n")
            with FakeWindowsHost(host, False):
                self.assertFalse(is_pch_include("Game", "game", directory))
                self.assertEqual(
                    clean_arguments(
                        ["g++", "-include", "Game", "-c", "a.cpp"],
                        "game", directory),
                    ["g++", "-include", "Game", "-c", "a.cpp"])
            with FakeWindowsHost(host, True):
                self.assertTrue(is_pch_include("Game", "game", directory))


class TestGccArgumentCleaning(unittest.TestCase):
    """GCC 私有参数与 PCH ``-include`` 的剔除。"""

    def test_gcc_only_arguments(self):
        for argument in ("-fno-keep-inline-dllexport", "-mthreads",
                         "-Wa,-mbig-obj"):
            self.assertTrue(is_gcc_only(argument), argument)
        for argument in ("-std=c++17", "-O2", 1, None):
            self.assertFalse(is_gcc_only(argument), argument)

    def test_clean_arguments_removes_gcc_only_and_pch_include(self):
        with temp_root() as directory:
            write_text(directory / "pch.h.gch", "fake-gch")
            cleaned = clean_arguments(
                ["g++", "-mthreads", "-include", "pch.h", "-c", "a.cpp"],
                "", directory)
        self.assertEqual(cleaned, ["g++", "-c", "a.cpp"])

    def test_clean_database_entries_reports_compilers_and_changes(self):
        with temp_root() as root:
            database = root / "compile_commands.json"
            entries = [{
                "directory": str(root),
                "file": "a.cpp",
                "command": "g++ -mthreads -c a.cpp",
            }]
            database.write_text(json.dumps(entries), encoding="utf-8")
            prepared, changed, compilers = clean_database_entries(
                entries, database)
        self.assertTrue(changed)
        self.assertEqual(compilers, ["g++"])
        self.assertEqual(prepared[0]["arguments"], ["g++", "-c", "a.cpp"])
        self.assertNotIn("command", prepared[0])

    def test_clean_database_entries_keeps_unchanged_entries_same(self):
        with temp_root() as root:
            database = root / "compile_commands.json"
            entries = [{
                "directory": str(root),
                "file": "a.cpp",
                "arguments": ["g++", "-std=c++17", "-c", "a.cpp"],
            }]
            database.write_text(json.dumps(entries), encoding="utf-8")
            prepared, changed, compilers = clean_database_entries(
                entries, database)
        self.assertFalse(changed)
        self.assertEqual(prepared[0]["arguments"],
                         ["g++", "-std=c++17", "-c", "a.cpp"])
        self.assertEqual(compilers, ["g++"])


class TestTidyTargetArguments(unittest.TestCase):
    """Windows 上给 clang-tidy 追加 MinGW target 参数（audit/standardize 共用）。"""

    def test_posix_is_empty(self):
        with FakeWindowsHost(host, False):
            self.assertEqual(tidy_target_arguments("g++", []), [])

    def test_minGW_compiler_gets_gnu_target(self):
        with FakeWindowsHost(host, True):
            self.assertEqual(tidy_target_arguments("g++", []),
                             ["--extra-arg=--target=" + MINGW_X86_64_TARGET])
            self.assertEqual(tidy_target_arguments("mingw32-make-g++.exe", []),
                             ["--extra-arg=--target=" + MINGW_X86_64_TARGET])

    def test_i686_compiler_gets_i686_target(self):
        with FakeWindowsHost(host, True):
            self.assertEqual(
                tidy_target_arguments("i686-w64-mingw32-g++.exe", []),
                ["--extra-arg=--target=" + MINGW_I686_TARGET])
            self.assertEqual(
                tidy_target_arguments("C:/msys32/mingw32/bin/gcc.exe", []),
                ["--extra-arg=--target=" + MINGW_X86_64_TARGET])

    def test_toolchain_root_is_appended_when_derivable(self):
        with temp_root() as root:
            (root / "ucrt64" / "bin").mkdir(parents=True)
            (root / "ucrt64" / "include").mkdir()
            compiler = str(root / "ucrt64" / "bin" / "g++.exe")
            with FakeWindowsHost(host, True):
                arguments = tidy_target_arguments(compiler, [])
            toolchain = str(root / "ucrt64").replace("\\", "/")
        self.assertEqual(arguments, [
            "--extra-arg=--target=" + MINGW_X86_64_TARGET,
            "--extra-arg=--gcc-toolchain=" + toolchain,
        ])

    def test_user_configured_arguments_are_not_duplicated(self):
        with FakeWindowsHost(host, True):
            self.assertEqual(
                tidy_target_arguments(
                    "g++", ["--extra-arg=--target=i686-w64-windows-gnu"]), [])
            self.assertEqual(
                tidy_target_arguments(
                    "g++", ["--extra-arg=--gcc-toolchain=/opt/mingw"]),
                ["--extra-arg=--target=" + MINGW_X86_64_TARGET])

    def test_msvc_and_clang_compilers_are_not_forced_to_gnu(self):
        # cl / clang-cl 是 MSVC ABI，clang++ 自带目标：强加 GNU target 会让
        # clang-tidy 按错误的 libstdc++ 解析，因此不追加（standardize 原实现
        # 对任意非 cl 编译器都追加，这里收敛为更精确的判定）。
        with FakeWindowsHost(host, True):
            for compiler in ("cl.exe", "clang-cl.exe",
                             '"C:/Program Files/LLVM/bin/clang++.exe"'):
                self.assertEqual(tidy_target_arguments(compiler, []),
                                 [], compiler)

    def test_unknown_compiler_is_not_guessed(self):
        with FakeWindowsHost(host, True):
            self.assertEqual(tidy_target_arguments("", []), [])
            self.assertEqual(tidy_target_arguments(None, []), [])

    def test_launcher_first_token_does_not_add_target(self):
        # D6：数据库首 token 是编译器启动器（ccache）时编译器未知，按
        # "不猜" 处理，不能因为 cc 前缀追加错误的 MinGW target。
        with FakeWindowsHost(host, True):
            for compiler in ("ccache", "ccache.exe", "c++filt"):
                self.assertEqual(tidy_target_arguments(compiler, []),
                                 [], compiler)

    def test_mingw_target_architecture_selection(self):
        self.assertEqual(mingw_target("x86_64-w64-mingw32-g++"),
                         MINGW_X86_64_TARGET)
        self.assertEqual(mingw_target("i686-w64-mingw32-g++"),
                         MINGW_I686_TARGET)
        self.assertEqual(mingw_target("i386-w64-mingw32-gcc"),
                         MINGW_I686_TARGET)


class TestWindowsCompilerDetection(TempRootCase):
    """数据库首条命令的编译器识别（target 参数的输入）。"""

    def _write_database(self, entries):
        path = self.root / "compile_commands.json"
        path.write_text(json.dumps(entries), encoding="utf-8")

    def test_arguments_form_returns_raw_token(self):
        compiler = str(self.root / "mingw64" / "bin" / "g++.exe")
        self._write_database([{
            "arguments": [compiler, "-c", "a.cpp"]}])
        self.assertEqual(database_compiler(self.root), compiler)

    def test_command_form_handles_quoted_compiler_path(self):
        self._write_database([{
            "command": '"C:/Program Files/LLVM/bin/clang++.exe" -c a.cpp'}])
        self.assertEqual(database_compiler(self.root),
                         "C:/Program Files/LLVM/bin/clang++.exe")

    def test_missing_or_broken_database_returns_empty(self):
        self.assertEqual(database_compiler(None), "")
        self.assertEqual(database_compiler(self.root), "")
        self._write_database(["not-a-dict"])
        self.assertEqual(database_compiler(self.root), "")

    def test_mingw_compiler_family_detection(self):
        for compiler in ("g++", "gcc", "cc", "c++",
                         "x86_64-w64-mingw32-g++",
                         "C:/msys64/ucrt64/bin/g++.exe"):
            self.assertTrue(is_mingw_compiler(compiler), compiler)
        for compiler in ("cl", "clang-cl", "clang++", "cl.exe"):
            self.assertFalse(is_mingw_compiler(compiler), compiler)

    def test_launchers_and_non_compiler_tools_are_not_gcc(self):
        # D6：以 cc/c++ 开头的启动器/工具不是编译器；误判会在 Windows 上
        # 追加错误的 --target（错误 ABI/libstdc++ 解析）。
        for compiler in ("ccache", "ccache.exe", "C:/tools/ccache.exe",
                         "c++filt", "c++filt.exe", "sccache", "distcc",
                         "cc1plus"):
            self.assertFalse(is_mingw_compiler(compiler), compiler)

    def test_versioned_and_cross_gcc_names_are_detected(self):
        for compiler in ("g++-13", "gcc-13.2", "aarch64-none-elf-g++"):
            self.assertTrue(is_mingw_compiler(compiler), compiler)

    def test_toolchain_root_requires_existing_include_dir(self):
        with temp_root() as root:
            (root / "ucrt64" / "bin").mkdir(parents=True)
            compiler = str(root / "ucrt64" / "bin" / "g++.exe")
            self.assertIsNone(mingw_toolchain_root(compiler))
            (root / "ucrt64" / "include").mkdir()
            self.assertEqual(mingw_toolchain_root(compiler),
                             str(root / "ucrt64").replace("\\", "/"))
        self.assertIsNone(mingw_toolchain_root("g++"))


if __name__ == "__main__":
    unittest.main()
