# -*- coding: utf-8 -*-
"""standardize_tool/compile_commands 的单元测试。"""

from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.standardize import compile_commands
from tests.support.ci.fakes import FakeTool, FakeWindowsHost


class TestCompileCommands(unittest.TestCase):
    """编译数据库适配：Windows 过滤 GCC 私有参数、POSIX 原样。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_database(self, entries):
        path = self.root / "compile_commands.json"
        path.write_text(json.dumps(entries), encoding="utf-8")
        return str(self.root)

    def test_prepare_tidy_compile_commands_strips_gcc_only_args_on_posix(self):
        # 清洗平台无关：POSIX 上也要剔除 clang 不认的 GCC 专有参数。
        directory = self._write_database([{
            "directory": str(self.root),
            "file": str(self.root / "a.cpp"),
            "arguments": ["g++", "-c", "-fno-keep-inline-dllexport",
                          "a.cpp"],
        }])
        with FakeWindowsHost(compile_commands.host, False):
            result = compile_commands.prepare_tidy_compile_commands(directory)
        self.assertEqual(result, str(self.root / "clang-tidy-db"))
        with open(str(Path(result) / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entry = json.load(stream)[0]
        self.assertEqual(entry["arguments"], ["g++", "-c", "a.cpp"])

    def test_prepare_tidy_compile_commands_keeps_clean_database_in_place(self):
        directory = self._write_database([{
            "directory": str(self.root),
            "file": str(self.root / "a.cpp"),
            "arguments": ["g++", "-c", "-O2", "a.cpp"],
        }])
        with FakeWindowsHost(compile_commands.host, False):
            result = compile_commands.prepare_tidy_compile_commands(directory)
        self.assertEqual(result, directory)
        self.assertFalse((self.root / "clang-tidy-db").exists())

    def test_prepare_tidy_compile_commands_strips_qmake_pch_include_on_posix(self):
        # qmake precompile_header 生成的 -include <TARGET>：TARGET.gch 是
        # 构建目录里的目录；clang 不认目录式 PCH，必须剔除。
        (self.root / "myapp.gch").mkdir()
        directory = self._write_database([{
            "directory": str(self.root),
            "file": str(self.root / "main.cpp"),
            "arguments": ["g++", "-c", "-include", "myapp", "-o", "main.o",
                          "main.cpp"],
        }])
        with FakeWindowsHost(compile_commands.host, False):
            result = compile_commands.prepare_tidy_compile_commands(directory)
        self.assertEqual(result, str(self.root / "clang-tidy-db"))
        with open(str(Path(result) / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entry = json.load(stream)[0]
        self.assertEqual(entry["arguments"],
                         ["g++", "-c", "-o", "main.o", "main.cpp"])

    def test_prepare_tidy_compile_commands_strips_missing_bare_pch_target(self):
        # 还没构建过时 <TARGET>.gch 不存在：值不存在且形如 target（无扩展
        # 名的裸名字）时按 PCH 处理。
        directory = self._write_database([{
            "directory": str(self.root),
            "file": str(self.root / "main.cpp"),
            "arguments": ["g++", "-c", "-include", "myapp", "main.cpp"],
        }])
        with FakeWindowsHost(compile_commands.host, False):
            result = compile_commands.prepare_tidy_compile_commands(directory)
        with open(str(Path(result) / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entry = json.load(stream)[0]
        self.assertEqual(entry["arguments"], ["g++", "-c", "main.cpp"])

    def test_prepare_tidy_compile_commands_keeps_real_header_include(self):
        # 用户真实头文件的 -include 不能被误删：存在的文件、以及靠 -I 找到
        # 的带扩展名缺失头文件都保留。
        (self.root / "config.h").write_text("#define X 1\n", encoding="utf-8")
        directory = self._write_database([{
            "directory": str(self.root),
            "file": str(self.root / "main.cpp"),
            "arguments": ["g++", "-c", "-include", "config.h",
                          "-include", "QtCore/qglobal.h", "main.cpp"],
        }])
        with FakeWindowsHost(compile_commands.host, False):
            result = compile_commands.prepare_tidy_compile_commands(directory)
        self.assertEqual(result, directory)
        self.assertFalse((self.root / "clang-tidy-db").exists())

    def test_prepare_tidy_compile_commands_strips_pch_from_command_string(self):
        (self.root / "myapp.gch").mkdir()
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps([{
            "directory": str(self.root),
            "file": str(self.root / "main.cpp"),
            "command": "g++ -c -include myapp -fno-keep-inline-dllexport -o main.o main.cpp",
        }]), encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, False):
            result = compile_commands.prepare_tidy_compile_commands(
                str(self.root))
        with open(str(Path(result) / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entry = json.load(stream)[0]
        self.assertEqual(entry["command"], "g++ -c -o main.o main.cpp")

    def test_prepare_tidy_compile_commands_windows_strips_gcc_only_args(self):
        directory = self._write_database([{
            "directory": "/build",
            "file": "src/a.cpp",
            "arguments": ["g++", "-c", "-fno-keep-inline-dllexport",
                          "-O2", "src/a.cpp"],
        }])
        with FakeWindowsHost(compile_commands.host, True):
            result = compile_commands.prepare_tidy_compile_commands(directory)
        with open(str(Path(result) / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entry = json.load(stream)[0]
        self.assertEqual(entry["arguments"], ["g++", "-c", "-O2", "src/a.cpp"])

    def test_tidy_target_arguments_posix_is_empty(self):
        directory = self._write_database([{
            "directory": "/build", "file": "src/a.cpp",
            "arguments": ["g++", "-c", "src/a.cpp"]}])
        with FakeWindowsHost(compile_commands.host, False):
            self.assertEqual(
                compile_commands.tidy_target_arguments(directory, []), [])

    def test_tidy_target_arguments_handles_quoted_compiler_paths(self):
        # command 字符串形态下编译器路径可能带引号/空格（MSVC 常见）：
        # "cl.exe" 必须识别为 MSVC 而不追加 GNU target；带引号的 clang++
        # 仍按 GNU 处理。分词失败会把 cl 误判成未知编译器。
        directory = self._write_database([{
            "directory": str(self.root), "file": "a.cpp",
            "command": '"C:/Program Files/MSVC/bin/cl.exe" /c a.cpp'}])
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.tidy_target_arguments(directory, []), [])
        directory = self._write_database([{
            "directory": str(self.root), "file": "a.cpp",
            "command": '"C:/Program Files/LLVM/bin/clang++.exe" -c a.cpp'}])
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.tidy_target_arguments(directory, []),
                [compile_commands.TIDY_TARGET_ARGUMENT])

    def _cmake_project(self, auto_compile_commands=False):
        """构造一个带 cmake 假工具的 CMake 工程配置。

        Args:
            auto_compile_commands (bool): 是否允许自动生成编译数据库。

        Returns:
            tuple[Path, dict]: 构建目录和标准配置。
        """
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        build = self.root / "build"
        tool = FakeTool(str(self.root), name="cmake",
                        create_dir=str(build),
                        create_file=str(build / "compile_commands.json"),
                        create_text="[]")
        return build, self._cfg(cmake=tool.config_path,
                                auto_compile_commands=auto_compile_commands)

    def _cfg(self, **overrides):
        cfg = {"root": str(self.root), "build_dir": str(self.root / "build"),
               "cmake": "cmake", "qmake": "qmake",
               "compiledb": "compiledb", "bear": "bear", "make": "make",
               "project_file": None, "auto_compile_commands": False}
        cfg.update(overrides)
        return cfg

    def test_find_compile_commands_searches_candidates(self):
        self.assertIsNone(compile_commands.find_compile_commands(self._cfg()))
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self.assertEqual(compile_commands.find_compile_commands(self._cfg()),
                         str(self.root))
        database.unlink()
        build = self.root / "build"
        build.mkdir()
        (build / "compile_commands.json").write_text("[]", encoding="utf-8")
        self.assertEqual(compile_commands.find_compile_commands(self._cfg()),
                         str(build))

    def test_find_compile_commands_deduplicates_candidates(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        cfg = self._cfg(build_dir=str(self.root))
        self.assertEqual(compile_commands.find_compile_commands(cfg),
                         str(self.root))

    def test_generate_compile_commands_with_cmake(self):
        build, cfg = self._cmake_project()
        self.assertEqual(compile_commands.generate_compile_commands(cfg),
                         str(build))

    def test_generate_compile_commands_with_qmake_and_compiledb(self):
        (self.root / "app.pro").write_text("SOURCES += a.cpp\n",
                                           encoding="utf-8")
        build = self.root / "build"
        qmake = FakeTool(str(self.root), name="qmake")
        compiledb = FakeTool(str(self.root), name="compiledb",
                             create_dir=str(build),
                             create_file=str(build / "compile_commands.json"),
                             create_text="[]")
        cfg = self._cfg(qmake=qmake.config_path,
                        compiledb=compiledb.config_path)
        self.assertEqual(compile_commands.generate_compile_commands(cfg),
                         str(build))

    def _tool_calls(self, name):
        """读取 FakeTool 记录的 argv 列表。"""
        path = self.root / (name + ".calls.jsonl")
        with open(str(path), "r", encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]

    def test_generate_compile_commands_passes_cmake_args(self):
        build, cfg = self._cmake_project()
        cfg["cmake_args"] = ["-DFOO=1", "-DBAR=ON"]
        self.assertEqual(compile_commands.generate_compile_commands(cfg),
                         str(build))
        calls = self._tool_calls("cmake")
        self.assertEqual(calls[0][-2:], ["-DFOO=1", "-DBAR=ON"])
        self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", calls[0])

    def test_generate_compile_commands_passes_qmake_args_before_project_file(self):
        project = self.root / "app.pro"
        project.write_text("SOURCES += a.cpp\n", encoding="utf-8")
        build = self.root / "build"
        qmake = FakeTool(str(self.root), name="qmake")
        compiledb = FakeTool(str(self.root), name="compiledb",
                             create_dir=str(build),
                             create_file=str(build / "compile_commands.json"),
                             create_text="[]")
        cfg = self._cfg(qmake=qmake.config_path,
                        compiledb=compiledb.config_path,
                        qmake_args=["-after", "CONFIG-=precompile_header"])
        self.assertEqual(compile_commands.generate_compile_commands(cfg),
                         str(build))
        calls = self._tool_calls("qmake")
        self.assertEqual(calls[0][:2],
                         ["-after", "CONFIG-=precompile_header"])
        self.assertEqual(calls[0][-1], str(project))

    def test_generate_compile_commands_reports_undetectable_project(self):
        self.assertIsNone(
            compile_commands.generate_compile_commands(self._cfg()))

    def test_generate_compile_commands_handles_cmake_failure(self):
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        tool = FakeTool(str(self.root), name="cmake", exit_code=1,
                        stderr="boom")
        cfg = self._cfg(cmake=tool.config_path)
        self.assertIsNone(compile_commands.generate_compile_commands(cfg))

    def test_prepare_compile_commands_found_and_disabled(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self.assertEqual(
            compile_commands.prepare_compile_commands(self._cfg()),
            str(self.root))
        database.unlink()
        self.assertIsNone(
            compile_commands.prepare_compile_commands(self._cfg()))

    def test_prepare_compile_commands_generates_when_enabled(self):
        build, cfg = self._cmake_project(auto_compile_commands=True)
        self.assertEqual(
            compile_commands.prepare_compile_commands(cfg), str(build))

    def test_prepare_tidy_compile_commands_rejects_bad_databases(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeTool, FakeWindowsHost
        self.assertIsNone(
            compile_commands.prepare_tidy_compile_commands(None))
        with FakeWindowsHost(compile_commands.host, False):
            self.assertEqual(
                compile_commands.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))
        database = self.root / "compile_commands.json"
        database.write_text("not json", encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))
        database.write_text('{"bad": 1}', encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))

    def test_prepare_tidy_compile_commands_filters_windows_entries(self):
        import json as json_module
        from tests.support.ci.fakes import FakeTool, FakeWindowsHost
        database = self.root / "compile_commands.json"
        database.write_text(json_module.dumps([
            "ignore", {"arguments": ["g++", "-mthreads", "-c", "a.cpp"]},
            {"command": "g++ -Wa,-foo -c a.cpp"},
        ]), encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, True):
            result = compile_commands.prepare_tidy_compile_commands(
                str(self.root))
        self.assertEqual(result, str(self.root / "clang-tidy-db"))
        with open(str(Path(result) / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entries = json_module.load(stream)
        self.assertEqual(entries[1]["arguments"], ["g++", "-c", "a.cpp"])
        self.assertEqual(entries[2]["command"], "g++ -c a.cpp")

    def test_prepare_tidy_compile_commands_reports_write_failure(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeTool, FakeWindowsHost
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, True), mock.patch(
                "json.dump", side_effect=OSError("denied")):
            self.assertEqual(
                compile_commands.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))

    def test_tidy_target_arguments_selection(self):
        import json as json_module
        from tests.support.ci.fakes import FakeTool, FakeWindowsHost
        directory = str(self.root)
        with FakeWindowsHost(compile_commands.host, False):
            self.assertEqual(
                compile_commands.tidy_target_arguments(directory, []), [])
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.tidy_target_arguments(None, []), [])
            self.assertEqual(
                compile_commands.tidy_target_arguments(
                    directory, ["--extra-arg=--target=x"]), [])
        database = self.root / "compile_commands.json"
        database.write_text(json_module.dumps([
            {"arguments": ["cl", "/c", "a.cpp"]}]), encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.tidy_target_arguments(directory, []), [])
        database.write_text(json_module.dumps([
            {"arguments": ["g++", "-std=c++17", "-c", "a.cpp"]}]),
            encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.tidy_target_arguments(directory, []),
                [compile_commands.TIDY_TARGET_ARGUMENT])
        database.unlink()
        with FakeWindowsHost(compile_commands.host, True):
            self.assertEqual(
                compile_commands.tidy_target_arguments(directory, []),
                [compile_commands.TIDY_TARGET_ARGUMENT])

    def test_prepare_compile_commands_without_generation(self):
        cfg = self._cfg(auto_compile_commands=True)
        self.assertIsNone(
            compile_commands.prepare_compile_commands(cfg))

    # ---- 编译数据库新鲜度 ----

    _OLD_MTIME = 1600000000
    _NEW_MTIME = 1700000000

    def _touch(self, path, timestamp):
        """设置文件 mtime，返回绝对路径名。"""
        os.utime(str(path), (timestamp, timestamp))
        return str(path)

    def _write_stale_database(self):
        """写一个 mtime 很旧的根目录数据库，返回 (路径, 数据文件)。"""
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        source = self.root / "a.cpp"
        source.write_text("int x;\n", encoding="utf-8")
        self._touch(database, self._OLD_MTIME)
        self._touch(source, self._NEW_MTIME)
        return database, source

    def test_find_stale_database_input_detects_newer_source(self):
        database, source = self._write_stale_database()
        self.assertEqual(
            compile_commands.find_stale_database_input(
                self._cfg(), str(self.root), [str(source)]),
            str(source))

    def test_find_stale_database_input_ignores_equal_mtime(self):
        database, source = self._write_stale_database()
        self._touch(source, self._OLD_MTIME)
        self.assertIsNone(
            compile_commands.find_stale_database_input(
                self._cfg(), str(self.root), [str(source)]))

    def test_find_stale_database_input_detects_newer_project_file(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self._touch(database, self._OLD_MTIME)
        cmake = self.root / "CMakeLists.txt"
        cmake.write_text("project(x)\n", encoding="utf-8")
        self._touch(cmake, self._NEW_MTIME)
        self.assertEqual(
            compile_commands.find_stale_database_input(
                self._cfg(), str(self.root)),
            str(cmake))

    def test_prepare_compile_commands_warns_stale_without_touching_db(self):
        database, source = self._write_stale_database()
        before = os.stat(str(database)).st_mtime
        cfg = self._cfg(auto_compile_commands=False)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(
                cfg, [str(source)]))
        self.assertEqual(result, str(self.root))
        self.assertIn("compile database may be stale", output)
        self.assertIn("regenerate it with", output)
        self.assertEqual(os.stat(str(database)).st_mtime, before)
        self.assertEqual(database.read_text(encoding="utf-8"), "[]")

    def test_prepare_compile_commands_regenerates_stale_database(self):
        database, source = self._write_stale_database()
        build = self.root / "build"
        if not build.is_dir():
            os.makedirs(str(build))
        (build / "Makefile").write_text("all:\n", encoding="utf-8")
        (build / "main.cpp").write_text("int main() { return 0; }\n",
                                        encoding="utf-8")
        make = FakeTool(str(self.root), name="make",
                        stdout="g++ -c -I. -o main.o main.cpp\n")
        cfg = self._cfg(build_dir=str(build), make=make.config_path,
                        auto_compile_commands=True)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(
                cfg, [str(source)]))
        self.assertEqual(result, str(build))
        self.assertIn("compile database may be stale", output)
        self.assertIn("regenerating the compile database", output)
        self.assertTrue((build / "compile_commands.json").is_file())
        # auto 模式只重生成，不删除/改写外部数据库。
        self.assertEqual(database.read_text(encoding="utf-8"), "[]")

    def test_prepare_compile_commands_fresh_database_does_not_warn(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        source = self.root / "a.cpp"
        source.write_text("int x;\n", encoding="utf-8")
        self._touch(source, self._OLD_MTIME)
        self._touch(database, self._NEW_MTIME)
        cfg = self._cfg(auto_compile_commands=False)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(
                cfg, [str(source)]))
        self.assertEqual(result, str(self.root))
        self.assertNotIn("stale", output)

    def test_stale_database_suggestion_mentions_cmake(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self._touch(database, self._OLD_MTIME)
        cmake = self.root / "CMakeLists.txt"
        cmake.write_text("project(x)\n", encoding="utf-8")
        self._touch(cmake, self._NEW_MTIME)
        cfg = self._cfg(auto_compile_commands=False)
        _result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(cfg))
        self.assertIn("cmake -S", output)

    def test_stale_database_suggestion_mentions_qmake(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self._touch(database, self._OLD_MTIME)
        project = self.root / "app.pro"
        project.write_text("SOURCES += a.cpp\n", encoding="utf-8")
        self._touch(project, self._NEW_MTIME)
        cfg = self._cfg(auto_compile_commands=False)
        _result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(cfg))
        self.assertIn("qmake -after CONFIG-=precompile_header", output)

    # ---- 编译数据库健全性校验与原生解析回退 ----

    def _capture(self, callback):
        """执行回调并返回 (结果, stdout)。"""
        import contextlib
        import io as io_module
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            result = callback()
        return result, out.getvalue()

    def test_inspect_compile_commands_reports_paths(self):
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
        report = compile_commands.inspect_compile_commands(str(self.root))
        self.assertTrue(report["readable"])
        self.assertFalse(report["encoding_damaged"])
        self.assertEqual(report["entries"], 2)
        self.assertEqual(report["missing_file_count"], 1)
        self.assertIn(str(self.root / "gone.cpp"), report["missing_files"])
        self.assertEqual(report["missing_include_dir_count"], 1)
        self.assertIn(str(self.root / "missing_inc"),
                      report["missing_include_dirs"])

    def test_inspect_compile_commands_detects_latin1_mojibake(self):
        # 「档案」的 UTF-8 字节被按 latin-1 解码后的 mojibake（U+00E6 等）。
        mojibake = "\u00e6\u00a1\u00a3\u00e8\u00b7\u00af"
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps([{
            "directory": str(self.root),
            "file": "src/" + mojibake + ".cpp",
            "arguments": ["g++", "-c", "src/" + mojibake + ".cpp"],
        }]), encoding="utf-8")
        report = compile_commands.inspect_compile_commands(str(self.root))
        self.assertTrue(report["readable"])
        self.assertTrue(report["encoding_damaged"])

    def _write_unicode_database(self, entries):
        """写根目录 compile_commands.json（保留非 ASCII 字符）。"""
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps(entries, ensure_ascii=False),
                            encoding="utf-8")

    def test_inspect_compile_commands_accepts_legit_accented_paths(self):
        (self.root / "café.cpp").write_text("int a;\n", encoding="utf-8")
        (self.root / "naïve ü.cpp").write_text("int b;\n", encoding="utf-8")
        self._write_unicode_database([
            {"directory": str(self.root), "file": "café.cpp",
             "arguments": ["g++", "-I", ".", "-c", "café.cpp"]},
            {"directory": str(self.root), "file": "naïve ü.cpp",
             "arguments": ["g++", "-I", ".", "-c", "naïve ü.cpp"]},
        ])
        report = compile_commands.inspect_compile_commands(str(self.root))
        self.assertTrue(report["readable"])
        self.assertFalse(report["encoding_damaged"])
        self.assertEqual(report["missing_file_count"], 0)
        self.assertEqual(report["missing_include_dir_count"], 0)

    def test_inspect_compile_commands_accepts_chinese_paths(self):
        directory = self.root / "中文目录"
        directory.mkdir()
        (directory / "测试.cpp").write_text("int x;\n", encoding="utf-8")
        self._write_unicode_database([
            {"directory": str(self.root), "file": "中文目录/测试.cpp",
             "arguments": ["g++", "-I", "中文目录", "-c",
                           "中文目录/测试.cpp"]},
        ])
        report = compile_commands.inspect_compile_commands(str(self.root))
        self.assertTrue(report["readable"])
        self.assertFalse(report["encoding_damaged"])
        self.assertEqual(report["missing_file_count"], 0)

    def test_inspect_compile_commands_detects_mojibake_variants(self):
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
            report = compile_commands.inspect_compile_commands(str(self.root))
            self.assertTrue(report["readable"], case)
            self.assertTrue(report["encoding_damaged"], case)

    def test_prepare_compile_commands_accepts_legit_accented_path(self):
        source = self.root / "café.cpp"
        source.write_text("int x;\n", encoding="utf-8")
        self._write_unicode_database([{
            "directory": str(self.root), "file": "café.cpp",
            "arguments": ["g++", "-I", ".", "-c", "café.cpp"],
        }])
        cfg = self._cfg(auto_compile_commands=False)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.root))
        self.assertNotIn("encoding-damaged", output)

    def test_inspect_compile_commands_handles_invalid_database(self):
        self.assertFalse(
            compile_commands.inspect_compile_commands(None)["readable"])
        database = self.root / "compile_commands.json"
        database.write_text("not json", encoding="utf-8")
        self.assertFalse(
            compile_commands.inspect_compile_commands(str(self.root))["readable"])
        database.write_text("{}", encoding="utf-8")
        self.assertFalse(
            compile_commands.inspect_compile_commands(str(self.root))["readable"])

    def test_parse_make_dry_run_extracts_compile_commands(self):
        output = (
            "echo compiling main.o && g++ -c -I. -o main.o main.cpp\n"
            "g++ -o app main.o -lm\n"
            "g++ -c \\\n"
            "  -o cont.o cont.cpp\n"
            "make[1]: Entering directory '/proj/sub'\n"
            "gcc -c -O2 sub.c\n"
            "make[1]: Leaving directory '/proj/sub'\n")
        entries = compile_commands.parse_make_dry_run(output, "/proj")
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
        entries = compile_commands.parse_make_dry_run(output, base)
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
            win = compile_commands.parse_make_dry_run(
                "cd {0} && g++ -c -o a.o a.cpp\n".format(windows_sub),
                windows_base)
            self.assertEqual(win[0]["directory"],
                             os.path.normpath(windows_sub))
            windows_backslash = "C:\\build\\sub2"
            win2 = compile_commands.parse_make_dry_run(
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
        with mock.patch.object(compile_commands.host, "is_windows",
                               return_value=True):
            entries = compile_commands.parse_make_dry_run(output, "C:/build")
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
        with mock.patch.object(compile_commands.host, "is_windows",
                               return_value=True), \
                mock.patch.object(compile_commands, "is_absolute_path",
                                  side_effect=lambda value: ":" in value):
            entries = compile_commands.parse_make_dry_run(
                output, "C:\\build")
        self.assertEqual(entries[0]["arguments"],
                         ["g++", "-c", "-IC:\\Qt\\include", "-o",
                          "out\\a.o", "src\\a.cpp"])
        self.assertEqual(entries[1]["directory"], "C:\\build\\sub")

    def test_prepare_compile_commands_recovers_from_mojibake(self):
        build = self.root / "build"
        if not build.is_dir():
            os.makedirs(str(build))
        (build / "Makefile").write_text("all:\n", encoding="utf-8")
        (build / "main.cpp").write_text("int main() { return 0; }\n",
                                        encoding="utf-8")
        make = FakeTool(str(self.root), name="make",
                        stdout="g++ -c -I. -o main.o main.cpp\n")
        damaged = self.root / "compile_commands.json"
        damaged.write_text(json.dumps([{
            "directory": str(self.root),
            "file": "src/\u00e6\u00a1\u00a3.cpp",
            "arguments": ["g++", "-c", "src/\u00e6\u00a1\u00a3.cpp"],
        }]), encoding="utf-8")
        cfg = self._cfg(build_dir=str(build), make=make.config_path,
                        auto_compile_commands=True)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(cfg))
        self.assertEqual(result, str(build))
        self.assertIn("encoding-damaged", output)
        self.assertIn("native parser", output)
        with open(str(build / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entries = json.load(stream)
        self.assertEqual(entries[0]["file"], "main.cpp")

    def test_prepare_compile_commands_damaged_and_auto_disabled_fails(self):
        damaged = self.root / "compile_commands.json"
        damaged.write_text(json.dumps([{
            "directory": str(self.root),
            "file": "src/\u00e6\u00a1\u00a3.cpp",
            "arguments": ["g++", "-c", "src/\u00e6\u00a1\u00a3.cpp"],
        }]), encoding="utf-8")
        cfg = self._cfg(auto_compile_commands=False)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(cfg))
        self.assertIsNone(result)
        self.assertIn("encoding-damaged", output)
        self.assertIn("auto_compile_commands is disabled", output)

    def test_prepare_compile_commands_warns_about_missing_paths(self):
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps([{
            "directory": str(self.root), "file": "gone.cpp",
            "arguments": ["g++", "-I", "missing_inc", "-c", "gone.cpp"],
        }]), encoding="utf-8")
        cfg = self._cfg(auto_compile_commands=False)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.root))
        self.assertIn("does not exist", output)
        self.assertIn("missing -I/-isystem", output)

    def test_qmake_generation_uses_native_parser_not_compiledb_log(self):
        project = self.root / "app.pro"
        project.write_text("SOURCES += main.cpp\n", encoding="utf-8")
        build = self.root / "build"
        qmake = FakeTool(str(self.root), name="qmake",
                         create_dir=str(build),
                         create_file=str(build / "Makefile"),
                         create_text="all:\n")
        compiledb = FakeTool(str(self.root), name="compiledb", exit_code=1)
        make = FakeTool(str(self.root), name="make",
                        stdout="g++ -c -I. -o main.o main.cpp\n")
        cfg = self._cfg(qmake=qmake.config_path,
                        compiledb=compiledb.config_path,
                        make=make.config_path,
                        bear="no-such-bear-xyz",
                        auto_compile_commands=True)
        if not build.is_dir():
            os.makedirs(str(build))
        (build / "main.cpp").write_text("int main() { return 0; }\n",
                                        encoding="utf-8")
        result, output = self._capture(
            lambda: compile_commands.generate_compile_commands(cfg))
        self.assertEqual(result, str(build))
        # 新版 compiledb 的日志解析路径已移除：只尝试旧版 -n 直接生成，
        # 不再把 make 日志交给 compiledb -p 解析。
        compiledb_calls = self._tool_calls("compiledb")
        self.assertEqual(len(compiledb_calls), 1)
        self.assertEqual(compiledb_calls[0][0], "-n")
        self.assertFalse((build / "compiledb-build.log").exists())
        self.assertTrue((build / "compile_commands.json").is_file())

    def test_prepare_compile_commands_native_database_keeps_utf8_paths(self):
        # 工作区路径含中文时，原生解析器写出的数据库仍是合法 UTF-8，不应
        # 被误判为编码损坏。
        build = self.root / "构建输出"
        if not build.is_dir():
            os.makedirs(str(build))
        (build / "Makefile").write_text("all:\n", encoding="utf-8")
        (self.root / "main.cpp").write_text("int main() { return 0; }\n",
                                            encoding="utf-8")
        make = FakeTool(str(self.root), name="make",
                        stdout="g++ -c -o main.o ../main.cpp\n")
        cfg = self._cfg(build_dir=str(build), make=make.config_path,
                        auto_compile_commands=True)
        result, output = self._capture(
            lambda: compile_commands.prepare_compile_commands(cfg))
        self.assertEqual(result, str(build))
        self.assertNotIn("encoding-damaged", output)
        with open(str(build / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entries = json.load(stream)
        self.assertEqual(entries[0]["file"], "../main.cpp")

    def test_prepare_tidy_compile_commands_handles_existing_target(self):
        import json as json_module
        from tests.support.ci.fakes import FakeTool, FakeWindowsHost
        database = self.root / "compile_commands.json"
        database.write_text(json_module.dumps([
            {"arguments": ["g++", "-c", "a.cpp"]},
            {"command": "g++ -c a.cpp"},
            {},
        ]), encoding="utf-8")
        with FakeWindowsHost(compile_commands.host, True):
            first = compile_commands.prepare_tidy_compile_commands(
                str(self.root))
            second = compile_commands.prepare_tidy_compile_commands(
                str(self.root))
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
