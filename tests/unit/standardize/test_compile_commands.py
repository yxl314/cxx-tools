# -*- coding: utf-8 -*-
"""standardize/compile_db 的单元测试。"""

from pathlib import Path
import json
import os
import tempfile
import unittest


from cxx_tools.common import host
from cxx_tools.common.compile_db.generate import make_tool_name
from cxx_tools.standardize import config
from cxx_tools.standardize.compile_db import generate, validate
from tests.support.ci.fakes import FakeTool, FakeWindowsHost


def generated_database_text(root):
    """返回假生成器应写出的非空编译数据库文本。

    common 的生成器契约要求"生成成功 = 数据库非空"：真实 compiledb 在
    qmake SUBDIRS 新构建目录上会 rc=0 却写 ``[]``，所以空数组现在按生成
    失败回退。测试里的假 cmake/compiledb 必须写出真实条目。

    Args:
        root (str | Path): 项目根目录。

    Returns:
        str: 单条目的 compile_commands.json 文本。
    """
    source = Path(root) / "src" / "a.cpp"
    return json.dumps([{
        "directory": str(root),
        "file": str(source),
        "command": "c++ -c " + str(source),
    }], ensure_ascii=False)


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

    def _prepare_tidy(self, directory):
        """以 POSIX 宿主身份准备 tidy 数据库。

        Args:
            directory (str): 已有 compile_commands.json 的目录。

        Returns:
            str: prepare_tidy_compile_commands 的结果。
        """
        with FakeWindowsHost(host, False):
            return validate.prepare_tidy_compile_commands(directory)

    def _read_tidy_entry(self, result):
        """读取生成的 tidy 数据库首个 entry。

        Args:
            result (str): 数据库目录。

        Returns:
            dict: 首个 compile_commands 条目。
        """
        path = Path(result) / "compile_commands.json"
        return json.loads(path.read_text(encoding="utf-8"))[0]

    def test_prepare_tidy_compile_commands_strips_gcc_only_args_on_posix(self):
        # 清洗平台无关：POSIX 上也要剔除 clang 不认的 GCC 专有参数。
        directory = self._write_database([{
            "directory": str(self.root),
            "file": str(self.root / "a.cpp"),
            "arguments": ["g++", "-c", "-fno-keep-inline-dllexport",
                          "a.cpp"],
        }])
        result = self._prepare_tidy(directory)
        self.assertEqual(result, str(self.root / "clang-tidy-db"))
        entry = self._read_tidy_entry(result)
        self.assertEqual(entry["arguments"], ["g++", "-c", "a.cpp"])

    def test_prepare_tidy_compile_commands_keeps_clean_database_in_place(self):
        directory = self._write_database([{
            "directory": str(self.root),
            "file": str(self.root / "a.cpp"),
            "arguments": ["g++", "-c", "-O2", "a.cpp"],
        }])
        result = self._prepare_tidy(directory)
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
        result = self._prepare_tidy(directory)
        self.assertEqual(result, str(self.root / "clang-tidy-db"))
        entry = self._read_tidy_entry(result)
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
        result = self._prepare_tidy(directory)
        entry = self._read_tidy_entry(result)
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
        result = self._prepare_tidy(directory)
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
        with FakeWindowsHost(host, False):
            result = validate.prepare_tidy_compile_commands(
                str(self.root))
        entry = self._read_tidy_entry(result)
        self.assertEqual(entry["arguments"],
                         ["g++", "-c", "-o", "main.o", "main.cpp"])

    def test_prepare_tidy_compile_commands_windows_strips_gcc_only_args(self):
        directory = self._write_database([{
            "directory": "/build",
            "file": "src/a.cpp",
            "arguments": ["g++", "-c", "-fno-keep-inline-dllexport",
                          "-O2", "src/a.cpp"],
        }])
        with FakeWindowsHost(host, True):
            result = validate.prepare_tidy_compile_commands(directory)
        entry = self._read_tidy_entry(result)
        self.assertEqual(entry["arguments"], ["g++", "-c", "-O2", "src/a.cpp"])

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
                        create_text=generated_database_text(self.root))
        return build, self._cfg(cmake=tool.config_path,
                                auto_compile_commands=auto_compile_commands)

    def _cfg(self, **overrides):
        cfg = {"root": str(self.root), "build_dir": str(self.root / "build"),
               "cmake": "cmake", "qmake": "qmake",
               "compiledb": "no-such-compiledb", "bear": "bear", "make": "make",
               "project_file": None, "auto_compile_commands": False}
        cfg.update(overrides)
        return cfg

    def test_find_compile_commands_searches_candidates(self):
        self.assertIsNone(validate.find_compile_commands(self._cfg()))
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self.assertEqual(validate.find_compile_commands(self._cfg()),
                         str(self.root))
        database.unlink()
        build = self.root / "build"
        build.mkdir()
        (build / "compile_commands.json").write_text("[]", encoding="utf-8")
        self.assertEqual(validate.find_compile_commands(self._cfg()),
                         str(build))

    def test_find_compile_commands_deduplicates_candidates(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        cfg = self._cfg(build_dir=str(self.root))
        self.assertEqual(validate.find_compile_commands(cfg),
                         str(self.root))

    def test_generate_compile_commands_with_cmake(self):
        build, cfg = self._cmake_project()
        self.assertEqual(generate.generate_compile_commands(cfg),
                         str(build))

    def test_generate_compile_commands_with_qmake_and_compiledb(self):
        (self.root / "app.pro").write_text("SOURCES += a.cpp\n",
                                           encoding="utf-8")
        build = self.root / "build"
        qmake = FakeTool(str(self.root), name="qmake")
        compiledb = FakeTool(str(self.root), name="compiledb",
                             create_dir=str(build),
                             create_file=str(build / "compile_commands.json"),
                             create_text=generated_database_text(self.root))
        cfg = self._cfg(qmake=qmake.config_path,
                        compiledb=compiledb.config_path)
        self.assertEqual(generate.generate_compile_commands(cfg),
                         str(build))
        calls = self._tool_calls("compiledb")
        self.assertEqual(calls[0][:5],
                         ["-n", "-f", "make", "-c", make_tool_name("make")])

    def test_generate_compile_commands_with_qmake_and_native_parser(self):
        (self.root / "app.pro").write_text("SOURCES += a.cpp\n",
                                           encoding="utf-8")
        build = self.root / "build"
        qmake = FakeTool(str(self.root), name="qmake")
        make = FakeTool(str(self.root), name="make",
                        stdout="g++ -c -I. -o a.o a.cpp\n")
        cfg = self._cfg(qmake=qmake.config_path, make=make.config_path)
        self.assertEqual(generate.generate_compile_commands(cfg),
                         str(build))

    def _tool_calls(self, name):
        """读取 FakeTool 记录的 argv 列表。"""
        path = self.root / (name + ".calls.jsonl")
        with open(str(path), "r", encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]

    def test_generate_compile_commands_passes_cmake_args(self):
        build, cfg = self._cmake_project()
        cfg["cmake_args"] = ["-DFOO=1", "-DBAR=ON"]
        self.assertEqual(generate.generate_compile_commands(cfg),
                         str(build))
        calls = self._tool_calls("cmake")
        self.assertEqual(calls[0][-2:], ["-DFOO=1", "-DBAR=ON"])
        self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", calls[0])

    def test_generate_compile_commands_passes_qmake_args_before_project_file(self):
        project = self.root / "app.pro"
        project.write_text("SOURCES += a.cpp\n", encoding="utf-8")
        build = self.root / "build"
        qmake = FakeTool(str(self.root), name="qmake")
        make = FakeTool(str(self.root), name="make",
                        stdout="g++ -c -I. -o a.o a.cpp\n")
        cfg = self._cfg(qmake=qmake.config_path, make=make.config_path,
                        qmake_args=["-after", "CONFIG-=precompile_header"])
        self.assertEqual(generate.generate_compile_commands(cfg),
                         str(build))
        calls = self._tool_calls("qmake")
        self.assertEqual(calls[0][:2],
                         ["-after", "CONFIG-=precompile_header"])
        self.assertEqual(calls[0][-1], str(project))

    def test_generate_compile_commands_reports_undetectable_project(self):
        self.assertIsNone(
            generate.generate_compile_commands(self._cfg()))

    def test_generate_compile_commands_handles_cmake_failure(self):
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        tool = FakeTool(str(self.root), name="cmake", exit_code=1,
                        stderr="boom")
        cfg = self._cfg(cmake=tool.config_path)
        self.assertIsNone(generate.generate_compile_commands(cfg))

    def test_prepare_compile_commands_found_and_disabled(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self.assertEqual(
            validate.prepare_compile_commands(self._cfg()),
            str(self.root))
        database.unlink()
        self.assertIsNone(
            validate.prepare_compile_commands(self._cfg()))

    def test_prepare_compile_commands_generates_when_enabled(self):
        build, cfg = self._cmake_project(auto_compile_commands=True)
        self.assertEqual(
            validate.prepare_compile_commands(cfg), str(build))

    def test_prepare_tidy_compile_commands_rejects_bad_databases(self):
        from tests.support.ci.fakes import FakeWindowsHost
        self.assertIsNone(
            validate.prepare_tidy_compile_commands(None))
        with FakeWindowsHost(host, False):
            self.assertEqual(
                validate.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))
        with FakeWindowsHost(host, True):
            self.assertEqual(
                validate.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))
        database = self.root / "compile_commands.json"
        database.write_text("not json", encoding="utf-8")
        with FakeWindowsHost(host, True):
            self.assertEqual(
                validate.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))
        database.write_text('{"bad": 1}', encoding="utf-8")
        with FakeWindowsHost(host, True):
            self.assertEqual(
                validate.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))

    def test_prepare_tidy_compile_commands_filters_windows_entries(self):
        import json as json_module
        from tests.support.ci.fakes import FakeWindowsHost
        database = self.root / "compile_commands.json"
        database.write_text(json_module.dumps([
            "ignore", {"arguments": ["g++", "-mthreads", "-c", "a.cpp"]},
            {"command": "g++ -Wa,-foo -c a.cpp"},
        ]), encoding="utf-8")
        with FakeWindowsHost(host, True):
            result = validate.prepare_tidy_compile_commands(
                str(self.root))
        self.assertEqual(result, str(self.root / "clang-tidy-db"))
        with open(str(Path(result) / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entries = json_module.load(stream)
        self.assertEqual(entries[1]["arguments"], ["g++", "-c", "a.cpp"])
        self.assertEqual(entries[2]["arguments"], ["g++", "-c", "a.cpp"])

    def test_prepare_tidy_compile_commands_reports_write_failure(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWindowsHost
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        with FakeWindowsHost(host, True), mock.patch(
                "json.dump", side_effect=OSError("denied")):
            self.assertEqual(
                validate.prepare_tidy_compile_commands(str(self.root)),
                str(self.root))

    def test_prepare_compile_commands_without_generation(self):
        cfg = self._cfg(auto_compile_commands=True)
        self.assertIsNone(
            validate.prepare_compile_commands(cfg))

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
            validate.find_stale_database_input(
                self._cfg(), str(self.root), [str(source)]),
            str(source))

    def test_find_stale_database_input_ignores_equal_mtime(self):
        database, source = self._write_stale_database()
        self._touch(source, self._OLD_MTIME)
        self.assertIsNone(
            validate.find_stale_database_input(
                self._cfg(), str(self.root), [str(source)]))

    def test_find_stale_database_input_detects_newer_project_file(self):
        database = self.root / "compile_commands.json"
        database.write_text("[]", encoding="utf-8")
        self._touch(database, self._OLD_MTIME)
        cmake = self.root / "CMakeLists.txt"
        cmake.write_text("project(x)\n", encoding="utf-8")
        self._touch(cmake, self._NEW_MTIME)
        self.assertEqual(
            validate.find_stale_database_input(
                self._cfg(), str(self.root)),
            str(cmake))

    def test_prepare_compile_commands_warns_stale_without_touching_db(self):
        database, source = self._write_stale_database()
        before = os.stat(str(database)).st_mtime
        cfg = self._cfg(auto_compile_commands=False)
        result, output = self._capture(
            lambda: validate.prepare_compile_commands(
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
            lambda: validate.prepare_compile_commands(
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
            lambda: validate.prepare_compile_commands(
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
            lambda: validate.prepare_compile_commands(cfg))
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
            lambda: validate.prepare_compile_commands(cfg))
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

    def _write_unicode_database(self, entries):
        """写根目录 compile_commands.json（保留非 ASCII 字符）。"""
        database = self.root / "compile_commands.json"
        database.write_text(json.dumps(entries, ensure_ascii=False),
                            encoding="utf-8")

    def test_prepare_compile_commands_accepts_legit_accented_path(self):
        source = self.root / "café.cpp"
        source.write_text("int x;\n", encoding="utf-8")
        self._write_unicode_database([{
            "directory": str(self.root), "file": "café.cpp",
            "arguments": ["g++", "-I", ".", "-c", "café.cpp"],
        }])
        cfg = self._cfg(auto_compile_commands=False)
        result, output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.root))
        self.assertNotIn("encoding-damaged", output)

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
            lambda: validate.prepare_compile_commands(cfg))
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
            lambda: validate.prepare_compile_commands(cfg))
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
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.root))
        self.assertIn("does not exist", output)
        self.assertIn("missing -I/-isystem", output)

    def test_qmake_generation_uses_native_parser(self):
        project = self.root / "app.pro"
        project.write_text("SOURCES += main.cpp\n", encoding="utf-8")
        build = self.root / "build"
        qmake = FakeTool(str(self.root), name="qmake",
                         create_dir=str(build),
                         create_file=str(build / "Makefile"),
                         create_text="all:\n")
        make = FakeTool(str(self.root), name="make",
                        stdout="g++ -c -I. -o main.o main.cpp\n")
        cfg = self._cfg(qmake=qmake.config_path, make=make.config_path,
                        bear="no-such-bear-xyz",
                        auto_compile_commands=True)
        if not build.is_dir():
            os.makedirs(str(build))
        (build / "main.cpp").write_text("int main() { return 0; }\n",
                                        encoding="utf-8")
        result, output = self._capture(
            lambda: generate.generate_compile_commands(cfg))
        self.assertEqual(result, str(build))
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
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(result, str(build))
        self.assertNotIn("encoding-damaged", output)
        with open(str(build / "compile_commands.json"),
                  encoding="utf-8") as stream:
            entries = json.load(stream)
        self.assertEqual(entries[0]["file"], "../main.cpp")

    def test_prepare_tidy_compile_commands_handles_existing_target(self):
        import json as json_module
        from tests.support.ci.fakes import FakeWindowsHost
        database = self.root / "compile_commands.json"
        database.write_text(json_module.dumps([
            {"arguments": ["g++", "-c", "a.cpp"]},
            {"command": "g++ -c a.cpp"},
            {},
        ]), encoding="utf-8")
        with FakeWindowsHost(host, True):
            first = validate.prepare_tidy_compile_commands(
                str(self.root))
            second = validate.prepare_tidy_compile_commands(
                str(self.root))
        self.assertEqual(first, second)


class TestTestProjectCompileCommands(unittest.TestCase):
    """独立测试工程（qmake/CMake）的数据库生成、校验与合并。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        (self.src / "main.cpp").write_text("int main() { return 0; }\n",
                                           encoding="utf-8")
        self.tests = self.root / "tests"
        self.tests.mkdir()
        (self.tests / "test.cpp").write_text("int test() { return 0; }\n",
                                             encoding="utf-8")
        self.main_build = self.root / "build"
        self._write_database(self.main_build, [self._entry(self.src / "main.cpp")])
        self._old_cwd = os.getcwd()
        os.chdir(str(self.root))

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def _entry(self, path):
        """构造一条最小可用的编译数据库条目。"""
        return {"directory": str(self.root), "file": str(path),
                "arguments": ["g++", "-c", str(path)]}

    def _write_database(self, directory, entries):
        """写目录下的 compile_commands.json。"""
        if not directory.is_dir():
            os.makedirs(str(directory))
        (directory / "compile_commands.json").write_text(
            json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    def _load(self, test_lines, tools=None):
        """写配置并返回解析后的完整配置。

        Args:
            test_lines (str): ``[test_project]`` 表内容。
            tools (dict | None): ``[standardize]`` 里要覆盖的工具配置。

        Returns:
            dict: 完整配置。
        """
        lines = [
            "[standardize]",
            'paths = ["src", "tests"]',
            "tidy = false",
            "auto_compile_commands = false",
            'build_dir = "build"',
            'compiledb = "no-such-compiledb"',
            'bear = "no-such-bear"',
        ]
        for key, value in (tools or {}).items():
            lines.append('{0} = "{1}"'.format(key, value))
        lines.extend(["[test_project]", test_lines])
        path = self.root / "standardize.toml"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return config.load_config(str(path))

    def _capture(self, callback):
        """执行回调并返回 (结果, stdout)。"""
        import contextlib
        import io as io_module
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            result = callback()
        return result, out.getvalue()

    def _tool_calls(self, name):
        """读取 FakeTool 记录的 argv 列表。"""
        path = self.root / (name + ".calls.jsonl")
        with open(str(path), "r", encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]

    def _merged_entries(self):
        """读取合并后的数据库条目。"""
        path = self.root / "build" / "compile-db" / "compile_commands.json"
        with open(str(path), "r", encoding="utf-8") as stream:
            return json.load(stream)

    def test_qmake_test_project_generates_and_merges_database(self):
        # qmake 测试工程：configure_args 原样排在工程文件之前、原生解析器
        # 生成数据库、make 构建、最后与主工程数据库合并。
        (self.tests / "tests.pro").write_text("SOURCES += test.cpp\n",
                                              encoding="utf-8")
        test_build = self.root / "build" / "tests"
        qmake = FakeTool(str(self.root), name="qmake",
                         create_dir=str(test_build),
                         create_file=str(test_build / "Makefile"),
                         create_text="all:\n")
        make = FakeTool(
            str(self.root), name="make",
            stdout="g++ -c -I. -o test.o {0}\n".format(
                self.tests / "test.cpp"))
        cfg = self._load(
            'build_system = "qmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/tests"\n'
            'project_file = "tests/tests.pro"\n'
            'configure_args = ["-after", "CONFIG-=precompile_header",'
            ' "CONFIG+=debug"]\n'
            "build = true\n",
            tools={"qmake": qmake.config_path, "make": make.config_path})
        result, _output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(
            result, str(self.root / "build" / "compile-db"))
        files = sorted(Path(item["file"]).name
                       for item in self._merged_entries())
        self.assertEqual(files, ["main.cpp", "test.cpp"])
        self.assertEqual(
            self._tool_calls("qmake")[0],
            ["-after", "CONFIG-=precompile_header", "CONFIG+=debug",
             str(self.tests / "tests.pro")])
        # 一次原生解析器的 make -n -B，一次 build=true 的实际构建。
        self.assertEqual(2, len(self._tool_calls("make")))

    def test_cmake_test_project_generates_and_merges_database(self):
        (self.tests / "CMakeLists.txt").write_text("project(t)\n",
                                                   encoding="utf-8")
        test_build = self.root / "build" / "cmake-tests"
        cmake = FakeTool(
            str(self.root), name="cmake",
            create_dir=str(test_build),
            create_file=str(test_build / "compile_commands.json"),
            create_text=json.dumps([self._entry(self.tests / "test.cpp")]))
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            'configure_args = ["-DFOO=1"]\n'
            "build = true\n",
            tools={"cmake": cmake.config_path})
        result, _output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(
            result, str(self.root / "build" / "compile-db"))
        files = sorted(Path(item["file"]).name
                       for item in self._merged_entries())
        self.assertEqual(files, ["main.cpp", "test.cpp"])
        calls = self._tool_calls("cmake")
        self.assertEqual(
            calls[0][:4],
            ["-S", str(self.tests), "-B", str(test_build)])
        self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", calls[0])
        self.assertEqual("-DFOO=1", calls[0][-1])
        # build=true：cmake --build <build_dir> --parallel <jobs>
        self.assertEqual(calls[1][:2], ["--build", str(test_build)])
        self.assertIn("--parallel", calls[1])

    def test_cmake_test_project_accepts_build_args(self):
        (self.tests / "CMakeLists.txt").write_text("project(t)\n",
                                                   encoding="utf-8")
        test_build = self.root / "build" / "cmake-tests"
        cmake = FakeTool(
            str(self.root), name="cmake",
            create_dir=str(test_build),
            create_file=str(test_build / "compile_commands.json"),
            create_text=json.dumps([self._entry(self.tests / "test.cpp")]))
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            'build_args = ["--config", "Debug"]\n'
            "build = true\n",
            tools={"cmake": cmake.config_path})
        self._capture(lambda: validate.prepare_compile_commands(cfg))
        calls = self._tool_calls("cmake")
        # build_args 原样追加给 cmake --build（不强行补 --），多配置生成器
        # 的 --config 才能生效。
        self.assertEqual(calls[1][-2:], ["--config", "Debug"])
        self.assertNotIn("--", calls[1])

    def test_cmake_test_project_finds_multi_config_database(self):
        (self.tests / "CMakeLists.txt").write_text("project(t)\n",
                                                   encoding="utf-8")
        test_build = self.root / "build" / "cmake-tests"
        cmake = FakeTool(
            str(self.root), name="cmake",
            create_dir=str(test_build / "Debug"),
            create_file=str(test_build / "Debug" / "compile_commands.json"),
            create_text=json.dumps([self._entry(self.tests / "test.cpp")]))
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            "build = false\n",
            tools={"cmake": cmake.config_path})
        result, _output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(
            result, str(self.root / "build" / "compile-db"))
        files = sorted(Path(item["file"]).name
                       for item in self._merged_entries())
        self.assertEqual(files, ["main.cpp", "test.cpp"])
        # build=false 时只 configure，不调用 cmake --build。
        self.assertEqual(1, len(self._tool_calls("cmake")))

    def test_cmake_configure_failure_does_not_fall_back_to_main_database(self):
        (self.tests / "CMakeLists.txt").write_text("project(t)\n",
                                                   encoding="utf-8")
        test_build = self.root / "build" / "cmake-tests"
        if not test_build.is_dir():
            os.makedirs(str(test_build))
        stale = test_build / "compile_commands.json"
        stale.write_text("not json", encoding="utf-8")
        cmake = FakeTool(str(self.root), name="cmake", exit_code=1,
                         stderr="boom")
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            "build = false\n",
            tools={"cmake": cmake.config_path})
        result, output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.main_build))
        self.assertIn("test_project cmake configure failed", output)
        self.assertIn("WARNING: test_project compile database is unavailable",
                      output)
        # 旧测试数据库被删除，不会被当成有效数据库合并。
        self.assertFalse(stale.exists())
        self.assertFalse(
            (self.root / "build" / "compile-db").exists())

    def test_cmake_without_database_reports_generator_hint(self):
        (self.tests / "CMakeLists.txt").write_text("project(t)\n",
                                                   encoding="utf-8")
        cmake = FakeTool(str(self.root), name="cmake")
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            "build = false\n",
            tools={"cmake": cmake.config_path})
        result, output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.main_build))
        self.assertIn("did not produce compile_commands.json", output)
        self.assertIn("Visual Studio", output)

    def test_cmake_empty_database_is_rejected(self):
        (self.tests / "CMakeLists.txt").write_text("project(t)\n",
                                                   encoding="utf-8")
        test_build = self.root / "build" / "cmake-tests"
        cmake = FakeTool(
            str(self.root), name="cmake",
            create_dir=str(test_build),
            create_file=str(test_build / "compile_commands.json"),
            create_text="[]")
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            "build = false\n",
            tools={"cmake": cmake.config_path})
        result, output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.main_build))
        self.assertIn("is empty", output)

    def test_cmake_database_with_invalid_entries_is_rejected(self):
        (self.tests / "CMakeLists.txt").write_text("project(t)\n",
                                                   encoding="utf-8")
        test_build = self.root / "build" / "cmake-tests"
        cmake = FakeTool(
            str(self.root), name="cmake",
            create_dir=str(test_build),
            create_file=str(test_build / "compile_commands.json"),
            create_text=json.dumps([{
                "directory": str(test_build),
                "file": str(self.tests / "test.cpp"),
            }]))
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            "build = false\n",
            tools={"cmake": cmake.config_path})
        result, output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(result, str(self.main_build))
        self.assertIn("invalid entries", output)

    def test_cmake_test_project_handles_unicode_and_space_paths(self):
        tests = self.root / "测试 工程"
        tests.mkdir()
        (tests / "CMakeLists.txt").write_text("project(t)\n",
                                              encoding="utf-8")
        test_build = self.root / "构建 输出"
        cmake = FakeTool(
            str(self.root), name="cmake",
            create_dir=str(test_build),
            create_file=str(test_build / "compile_commands.json"),
            create_text=json.dumps([self._entry(tests / "test.cpp")]))
        cfg = self._load(
            'build_system = "cmake"\n'
            'source_dir = "测试 工程"\n'
            'build_dir = "构建 输出"\n'
            "build = true\n",
            tools={"cmake": cmake.config_path})
        result, output = self._capture(
            lambda: validate.prepare_compile_commands(cfg))
        self.assertEqual(
            result, str(self.root / "build" / "compile-db"))
        self.assertNotIn("encoding-damaged", output)
        self.assertEqual(2, len(self._merged_entries()))


class TestMergeCompileCommands(unittest.TestCase):
    """主/测试工程数据库合并：按条目自己的 directory 解析 file。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.main_dir = self.root / "build"
        self.test_dir = self.root / "build" / "tests"
        self.main_dir.mkdir(parents=True)
        self.test_dir.mkdir(parents=True)
        self.cfg = {"build_dir": str(self.main_dir)}

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, directory, entries):
        (directory / "compile_commands.json").write_text(
            json.dumps(entries), encoding="utf-8")

    def _merged(self):
        path = self.main_dir / "compile-db" / "compile_commands.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_same_relative_name_in_two_directories_is_kept(self):
        """两个工程都有相对主名 main.cpp 时不能互相去重；否则丢编译命令。"""
        self._write(self.main_dir, [{
            "directory": str(self.main_dir), "file": "main.cpp",
            "arguments": ["g++", "-c", "main.cpp"]}])
        self._write(self.test_dir, [{
            "directory": str(self.test_dir), "file": "main.cpp",
            "arguments": ["g++", "-c", "main.cpp"]}])
        result = generate.merge_compile_commands(
            self.cfg, str(self.main_dir), str(self.test_dir))
        self.assertEqual(result, str(self.main_dir / "compile-db"))
        merged = self._merged()
        self.assertEqual(len(merged), 2)
        self.assertEqual(
            {entry["directory"] for entry in merged},
            {str(self.main_dir), str(self.test_dir)})

    def test_same_file_written_relative_and_absolute_is_deduped(self):
        """同一文件的相对/绝对两种写法应算出同一个去重键。"""
        source = self.main_dir / "main.cpp"
        source.write_text("int main() { return 0; }\n", encoding="utf-8")
        self._write(self.main_dir, [{
            "directory": str(self.main_dir), "file": "main.cpp",
            "arguments": ["g++", "-c", "main.cpp"]}])
        self._write(self.test_dir, [{
            "directory": str(self.test_dir), "file": str(source),
            "arguments": ["g++", "-c", str(source)]}])
        generate.merge_compile_commands(
            self.cfg, str(self.main_dir), str(self.test_dir))
        self.assertEqual(1, len(self._merged()))


if __name__ == "__main__":
    unittest.main()
