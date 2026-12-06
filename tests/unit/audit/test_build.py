# -*- coding: utf-8 -*-
"""``cxx_tools.audit.build`` 的单元测试（构建命令全部用替身，不启动真实工具）。"""

import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.audit.build import Builder, project_input_files
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.process import CommandResult
from cxx_tools.common.compile_db.generate import make_tool_name
from tests.support.audit.project import load_config_text, prepare_project, write_text
from tests.support.audit.project import temp_project

OK = CommandResult([], 0, "", "", 0.0)

CMAKE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"
build_dir = "build/audit"

[asan]
build_dir = "build/asan"
output = "artifacts/asan-demo"

[debug]
build_dir = "build/debug"

[tidy]
compile_commands = "compile_commands.json"

[compat]
[cpd]
"""

CMAKE_GENERATE_DB = CMAKE.replace(
    "[tidy]\ncompile_commands = \"compile_commands.json\"\n",
    "[tidy]\n")

UBSAN = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"
build_dir = "build/audit"

[tidy]
[compat]
[cpd]
[asan]
[debug]

[ubsan]
build_dir = "build/ubsan"
output = "artifacts/ubsan-demo"
checks = ["undefined", "integer"]
"""

QMAKE_TIDY = """
[project]
name = "qmake-demo"
root = "."
build_system = "qmake"
project_file = "demo.pro"
build_dir = "build/audit"
target = "demo_app"

[tidy]

[compat]
[cpd]
[asan]
[debug]
"""

QMAKE = """
[project]
name = "qmake-demo"
root = "."
build_system = "qmake"
project_file = "demo.pro"
build_dir = "build/audit"
target = "demo_app"

[debug]
build_dir = "build/debug"

[tidy]
[compat]
[cpd]
[asan]
"""

def _touch_executable(path):
    """写一个可执行的假产物。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fake-binary\n", encoding="utf-8")
    path.chmod(0o755)

class TestBuild(unittest.TestCase):
    """Builder 公开方法与 target 解析。"""

    def test_builder_run_build_asan_copies_output(self):
        with temp_project() as root:
            _touch_executable(root / "build/asan/demo")
            cfg = load_config_text(root, CMAKE)
            with mock.patch("cxx_tools.audit.build.run_command", return_value=OK):
                output = Builder(cfg).run_build("asan")
            self.assertEqual(output, root / "artifacts/asan-demo")
            self.assertTrue(output.read_text(encoding="utf-8"))
            if os.name != "nt":
                # Windows 没有 POSIX 执行位，只断言产物存在与内容。
                self.assertTrue(output.stat().st_mode & 0o111)

    def test_builder_run_build_ubsan_copies_output_and_passes_sanitizer_flags(self):
        with temp_project() as root:
            _touch_executable(root / "build/ubsan/demo")
            cfg = load_config_text(root, UBSAN)
            commands = []

            def fake_run(command, **kwargs):
                """记录 cmake 命令。"""
                commands.append(list(command))
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                output = Builder(cfg).run_build("ubsan")
            self.assertEqual(output, root / "artifacts/ubsan-demo")
            self.assertTrue(output.is_file())
        configure = next(cmd for cmd in commands if "-S" in cmd)
        self.assertTrue(any(
            item == "-DCMAKE_CXX_FLAGS=-fno-sanitize-recover=all "
                    "-fno-omit-frame-pointer -g "
                    "-fsanitize=undefined,integer"
            for item in configure))
        self.assertTrue(any(
            item == "-DCMAKE_EXE_LINKER_FLAGS=-fsanitize=undefined,integer"
            for item in configure))

    def test_builder_run_build_asan_project_root_dir_raises(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, CMAKE.replace('build_dir = "build/asan"',
                                    'build_dir = "."'))
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=AssertionError("不应执行构建命令")):
                with self.assertRaises(BuildError):
                    Builder(cfg).run_build("asan")

    def test_builder_run_build_asan_outside_root_raises(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, CMAKE.replace('build_dir = "build/asan"',
                                    'build_dir = "../outside"'))
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=AssertionError("不应执行构建命令")):
                with self.assertRaises(BuildError):
                    Builder(cfg).run_build("asan")

    def test_builder_ensure_compile_commands_explicit_missing_raises(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE)
            with self.assertRaises(BuildError):
                Builder(cfg).ensure_compile_commands()

    def test_ensure_compile_commands_explicit_rejects_mojibake_db(self):
        # #2：显式数据库也要健全性校验，坏编码给出可操作提示。
        with temp_project() as root:
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -Iæ¡\x8cé\x9d¢ -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json",
                       json.dumps(entry, ensure_ascii=False))
            cfg = load_config_text(root, CMAKE)
            with self.assertRaises(BuildError) as context:
                Builder(cfg).ensure_compile_commands()
        message = str(context.exception)
        self.assertIn("编码损坏", message)
        self.assertIn("非 ASCII", message)

    def test_ensure_compile_commands_explicit_rejects_missing_include(self):
        with temp_project() as root:
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -Igone -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json",
                       json.dumps(entry, ensure_ascii=False))
            cfg = load_config_text(root, CMAKE)
            with self.assertRaises(BuildError) as context:
                Builder(cfg).ensure_compile_commands()
        self.assertIn("-I/-isystem 目录不存在", str(context.exception))

    def test_ensure_compile_commands_explicit_rejects_missing_entry_file(self):
        with temp_project() as root:
            entry = [{
                "directory": str(root),
                "file": str(root / "missing.cpp"),
                "command": "c++ -c missing.cpp",
            }]
            write_text(root / "compile_commands.json",
                       json.dumps(entry, ensure_ascii=False))
            cfg = load_config_text(root, CMAKE)
            with self.assertRaises(BuildError) as context:
                Builder(cfg).ensure_compile_commands()
        self.assertIn("file 不存在", str(context.exception))

    def test_ensure_compile_commands_cmake_bad_db_falls_back_to_make_log(self):
        # #2：cmake 导出的数据库校验失败时，自己按 UTF-8 解析 make -n 日志。
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            build_dir = root / "build" / "audit"
            source = (root / "src" / "a.cpp").resolve()

            def fake_run(command, **kwargs):
                """cmake 产出坏数据库；make -n -B 返回可解析的 UTF-8 日志。"""
                if "-S" in command:
                    build_dir.mkdir(parents=True, exist_ok=True)
                    bad = [{
                        "directory": str(root),
                        "file": str(source),
                        "command": "c++ -Iæ¡\x8cé\x9d¢ -c " + str(source),
                    }]
                    (build_dir / "compile_commands.json").write_text(
                        json.dumps(bad, ensure_ascii=False), encoding="utf-8")
                    return OK
                if "-n" in command and "-B" in command:
                    return CommandResult(
                        list(command), 0,
                        "g++ -c -o a.o {0}\n".format(source.as_posix()),
                        "", 0.0)
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                builder = Builder(cfg)
                path = builder.ensure_compile_commands()
            entries = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(path, build_dir / "compile_commands.json")
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["file"]), source)
        self.assertTrue(any("校验未通过" in note
                            for note in builder.compile_db_notes))
        self.assertTrue(any("内置 make -n" in note
                            for note in builder.compile_db_notes))

    def test_ensure_compile_commands_cmake_bad_db_and_fallback_fail_raises(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            build_dir = root / "build" / "audit"

            def fake_run(command, **kwargs):
                """cmake 产出坏数据库；make 干跑输出里没有编译命令。"""
                if "-S" in command:
                    build_dir.mkdir(parents=True, exist_ok=True)
                    (build_dir / "compile_commands.json").write_text(
                        "not json", encoding="utf-8")
                    return OK
                if "-n" in command and "-B" in command:
                    return CommandResult(list(command), 0, "rm -f a.o\n", "", 0.0)
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                with self.assertRaises(BuildError) as context:
                    Builder(cfg).ensure_compile_commands()
        message = str(context.exception)
        self.assertIn("校验未通过", message)
        self.assertIn("没有可解析的编译命令", message)

    def test_ensure_compile_commands_qmake_bad_compiledb_falls_back(self):
        # #2：compiledb 在非 ASCII 路径上写出乱码数据库时回退到原生解析。
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, QMAKE_TIDY)
            build_dir = root / "build" / "audit"

            def fake_run(command, **kwargs):
                if command[0] == "qmake":
                    return OK
                if command[0] == "/fake/compiledb":
                    build_dir.mkdir(parents=True, exist_ok=True)
                    bad = [{
                        "directory": str(root),
                        "file": str(root / "src" / "a.cpp"),
                        "command": "c++ -Iæ¡\x8cé\x9d¢ -c src/a.cpp",
                    }]
                    (build_dir / "compile_commands.json").write_text(
                        json.dumps(bad, ensure_ascii=False), encoding="utf-8")
                    return OK
                if "-n" in command and "-B" in command:
                    return CommandResult(
                        list(command), 0,
                        "g++ -c -o a.o {0}\n".format(
                            (root / "src" / "a.cpp").resolve().as_posix()),
                        "", 0.0)
                return OK

            def fake_which(name):
                return "/fake/compiledb" if name == "compiledb" else None

            with mock.patch("cxx_tools.audit.build.which", side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                builder = Builder(cfg)
                path = builder.ensure_compile_commands()
            entries = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(entries), 1)
        self.assertTrue(any("compiledb" in note and "校验未通过" in note
                            for note in builder.compile_db_notes))
        self.assertTrue(any("内置 make -n" in note
                            for note in builder.compile_db_notes))

    def test_ensure_compile_commands_reuses_fresh_existing_db(self):
        # #8：自动生成路径下，与项目文件同步的既有数据库直接复用。
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            build_dir = root / "build" / "audit"
            build_dir.mkdir(parents=True)
            database = build_dir / "compile_commands.json"
            database.write_text("[]\n", encoding="utf-8")
            future = database.stat().st_mtime + 1000
            os.utime(database, (future, future))
            builder = Builder(cfg)
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=AssertionError("不应重新生成")):
                path = builder.ensure_compile_commands()
            notes = builder.compile_db_notes
        self.assertEqual(path, database)
        self.assertTrue(any("复用现有" in note for note in notes))

    def test_ensure_compile_commands_stale_db_is_regenerated_with_warning(self):
        # #8：过期数据库在默认 warn 策略下输出显著 WARNING 并重新生成。
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            build_dir = root / "build" / "audit"
            build_dir.mkdir(parents=True)
            database = build_dir / "compile_commands.json"
            database.write_text("[]\n", encoding="utf-8")
            old = database.stat().st_mtime - 1000
            os.utime(database, (old, old))
            commands = []

            def fake_run(command, **kwargs):
                """记录命令并重新导出数据库。"""
                commands.append(list(command))
                if "-S" in command:
                    database.write_text("[]\n", encoding="utf-8")
                return OK

            builder = Builder(cfg)
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                path = builder.ensure_compile_commands()
            notes = builder.compile_db_notes
        self.assertEqual(path, database)
        self.assertTrue(commands)
        self.assertTrue(any(note.startswith("WARNING") and "过期" in note
                            for note in notes))
        self.assertTrue(any("重新生成" in note for note in notes))

    def test_ensure_compile_commands_cmake_success_without_new_db_does_not_reuse_stale(self):
        # 旧数据库在“重新生成”路径上必须先删除；cmake 退出 0 但没有写新库时
        # 不能把旧库当成这次生成的结果继续使用。
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            build_dir = root / "build" / "audit"
            build_dir.mkdir(parents=True)
            database = build_dir / "compile_commands.json"
            database.write_text("[]\n", encoding="utf-8")
            old = database.stat().st_mtime - 1000
            os.utime(database, (old, old))

            def fake_run(command, **kwargs):
                """cmake 成功退出但不写数据库；make 回退也没有输出。"""
                if "-S" in command:
                    return OK
                return CommandResult(list(command), 0, "", "", 0.0)

            builder = Builder(cfg)
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                with self.assertRaises(BuildError):
                    builder.ensure_compile_commands()
            self.assertFalse(database.exists())

    def test_ensure_compile_commands_regenerate_policy_ignores_fresh_db(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            cfg = dataclasses.replace(
                cfg, tidy=dataclasses.replace(
                    cfg.tidy, db_stale_policy="regenerate"))
            build_dir = root / "build" / "audit"
            build_dir.mkdir(parents=True)
            database = build_dir / "compile_commands.json"
            database.write_text("[]\n", encoding="utf-8")
            future = database.stat().st_mtime + 1000
            os.utime(database, (future, future))
            commands = []

            def fake_run(command, **kwargs):
                """记录命令并重新导出数据库。"""
                commands.append(list(command))
                if "-S" in command:
                    database.write_text("[]\n", encoding="utf-8")
                return OK

            builder = Builder(cfg)
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                builder.ensure_compile_commands()
            notes = builder.compile_db_notes
        self.assertTrue(commands)
        self.assertTrue(any("regenerate" in note for note in notes))

    def test_ensure_compile_commands_ignore_policy_reuses_stale_db(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            cfg = dataclasses.replace(
                cfg, tidy=dataclasses.replace(
                    cfg.tidy, db_stale_policy="ignore"))
            build_dir = root / "build" / "audit"
            build_dir.mkdir(parents=True)
            database = build_dir / "compile_commands.json"
            database.write_text("[]\n", encoding="utf-8")
            old = database.stat().st_mtime - 1000
            os.utime(database, (old, old))
            builder = Builder(cfg)
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=AssertionError("不应重新生成")):
                path = builder.ensure_compile_commands()
            notes = builder.compile_db_notes
        self.assertEqual(path, database)
        self.assertTrue(any("ignore" in note for note in notes))
        self.assertFalse(any(note.startswith("WARNING") for note in notes))

    def test_ensure_compile_commands_explicit_stale_db_warns(self):
        with temp_project() as root:
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -c src/a.cpp",
            }]
            database = write_text(root / "compile_commands.json",
                                  json.dumps(entry))
            old = database.stat().st_mtime - 1000
            os.utime(database, (old, old))
            cfg = load_config_text(root, CMAKE)
            builder = Builder(cfg)
            path = builder.ensure_compile_commands()
            notes = builder.compile_db_notes
        self.assertEqual(path, database)
        self.assertTrue(any(note.startswith("WARNING") and "过期" in note
                            for note in notes))
        self.assertTrue(any("不会自动重写" in note for note in notes))

    def test_builder_ensure_compile_commands_cmake_returns_path(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)

            def fake_run(command, **kwargs):
                """模拟 cmake 导出编译数据库。"""
                build_dir = Path(command[command.index("-B") + 1])
                build_dir.mkdir(parents=True, exist_ok=True)
                (build_dir / "compile_commands.json").write_text(
                    "[]\n", encoding="utf-8")
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                path = Builder(cfg).ensure_compile_commands()
            self.assertEqual(path, root / "build/audit/compile_commands.json")
            self.assertTrue(path.is_file())

    def test_builder_run_build_debug_qmake_passes_target_variable(self):
        # qmake 命令行里的 TARGET=/QMAKE_CXX= 是 qmake 的对外调用契约。
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, QMAKE)
            # Windows 上 make 名由 host.default_make() 决定（mingw32-make/
            # jom/nmake），不能硬编码 "make"。
            make_cmd = make_tool_name(cfg.tools.make)
            commands = []

            def fake_run(command, **kwargs):
                """记录 qmake/make 命令并生成假产物。"""
                commands.append(list(command))
                if command[0] == make_cmd:
                    _touch_executable(root / "build/debug/demo_app")
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                found = Builder(cfg).run_build("debug")
            self.assertEqual(found, root / "build/debug/demo_app")
            self.assertTrue(any("TARGET=demo_app" in cmd for cmd in commands))
            self.assertTrue(any("QMAKE_CXX=clang++" in cmd for cmd in commands))

    def test_builder_ensure_compile_commands_qmake_without_tools_raises(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(
                root, QMAKE.replace("[tidy]\n",
                                    "[tidy]\n"))
            with mock.patch("cxx_tools.audit.build.run_command", return_value=OK), \
                 mock.patch("cxx_tools.audit.build.which", return_value=None):
                with self.assertRaises(BuildError):
                    Builder(cfg).ensure_compile_commands()

    def test_builder_run_build_asan_passes_configured_compiler(self):
        # cmake 命令行里的 -DCMAKE_CXX_COMPILER= 是 cmake 的对外调用契约。
        with temp_project() as root:
            _touch_executable(root / "build/asan/demo")
            cfg = load_config_text(root, CMAKE)
            commands = []

            def fake_run(command, **kwargs):
                """记录 cmake 命令。"""
                commands.append(list(command))
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                Builder(cfg).run_build("asan")
        self.assertTrue(any("-DCMAKE_CXX_COMPILER=clang++" in cmd
                            for cmd in commands))

    def test_ensure_compile_commands_cmake_configure_failure_raises(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            with mock.patch("cxx_tools.audit.build.run_command",
                            return_value=CommandResult(["cmake"], 1, "", "e", 0.0)):
                with self.assertRaises(BuildError):
                    Builder(cfg).ensure_compile_commands()

    def test_ensure_compile_commands_cmake_missing_db_raises(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            with mock.patch("cxx_tools.audit.build.run_command", return_value=OK):
                with self.assertRaises(BuildError):
                    Builder(cfg).ensure_compile_commands()

    def test_ensure_compile_commands_unsupported_system_raises(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            broken = dataclasses.replace(
                cfg, project=dataclasses.replace(cfg.project,
                                                 build_system="custom"))
            with self.assertRaises(BuildError):
                Builder(broken).ensure_compile_commands()

    def test_ensure_compile_commands_qmake_configure_failure_raises(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, QMAKE_TIDY)
            with mock.patch("cxx_tools.audit.build.run_command",
                            return_value=CommandResult(["qmake"], 1, "", "e", 0.0)):
                with self.assertRaises(BuildError):
                    Builder(cfg).ensure_compile_commands()

    def test_ensure_compile_commands_qmake_bear_success_removes_stale_db(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            build_dir = root / "build/audit"
            build_dir.mkdir(parents=True)
            (build_dir / "compile_commands.json").write_text("stale")
            cfg = load_config_text(root, QMAKE_TIDY)

            def fake_run(command, **kwargs):
                if "--" in command or "bear" in " ".join(command):
                    (build_dir / "compile_commands.json").write_text("[]")
                return OK

            with mock.patch(
                    "cxx_tools.audit.build.which",
                    side_effect=lambda name: "/fake/" + name), \
                 mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                path = Builder(cfg).ensure_compile_commands()
            self.assertEqual(path, build_dir / "compile_commands.json")

    def test_ensure_compile_commands_qmake_failure_discards_stale_db(self):
        # 生成失败时旧数据库不能残留：先删旧文件，避免把上一次产物当成这次结果。
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            build_dir = root / "build/audit"
            build_dir.mkdir(parents=True)
            stale = build_dir / "compile_commands.json"
            stale.write_text("stale", encoding="utf-8")
            cfg = load_config_text(root, QMAKE_TIDY)

            def fake_run(command, **kwargs):
                if os.path.basename(command[0]).lower().startswith("qmake"):
                    return OK
                return CommandResult(list(command), 1, "", "e", 0.0)

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run), \
                 mock.patch("cxx_tools.audit.build.which", return_value=None):
                with self.assertRaises(BuildError):
                    Builder(cfg).ensure_compile_commands()
            self.assertFalse(stale.exists())

    def test_ensure_compile_commands_qmake_compiledb_fallback_succeeds(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            build_dir = root / "build/audit"
            cfg = load_config_text(root, QMAKE_TIDY)

            def fake_run(command, **kwargs):
                if command[0] == "/fake/bear":
                    return CommandResult(command, 1, "", "e", 0.0)
                if command[:2] == ["/fake/compiledb", "-n"]:
                    (build_dir / "compile_commands.json").write_text("[]")
                return OK

            def fake_which(name):
                if name == "bear":
                    return "/fake/bear"
                return "/fake/compiledb"

            with mock.patch("cxx_tools.audit.build.which", side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                path = Builder(cfg).ensure_compile_commands()
            self.assertEqual(path, build_dir / "compile_commands.json")

    def test_ensure_compile_commands_qmake_bear_only_succeeds(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            build_dir = root / "build/audit"
            cfg = load_config_text(root, QMAKE_TIDY)

            def fake_run(command, **kwargs):
                (build_dir / "compile_commands.json").write_text("[]")
                return OK

            def fake_which(name):
                return "/fake/bear" if name == "bear" else None

            with mock.patch("cxx_tools.audit.build.which", side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                path = Builder(cfg).ensure_compile_commands()
            self.assertEqual(path, build_dir / "compile_commands.json")

    def test_ensure_compile_commands_qmake_generators_fail_raises(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, QMAKE_TIDY)

            def fake_run(command, **kwargs):
                if command[0] == "qmake":
                    return OK
                return CommandResult(command, 1, "", "e", 0.0)

            with mock.patch("cxx_tools.audit.build.which",
                            side_effect=lambda name: "/fake/" + name), \
                 mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                with self.assertRaises(BuildError):
                    Builder(cfg).ensure_compile_commands()

    def test_ensure_compile_commands_cmake_passes_configure_args(self):
        # 自动生成编译数据库时，project.configure_args 追加到 cmake configure。
        with temp_project() as root:
            cfg = load_config_text(
                root,
                CMAKE_GENERATE_DB.replace(
                    'build_dir = "build/audit"',
                    'build_dir = "build/audit"\n'
                    'configure_args = ["-DCMAKE_BUILD_TYPE=Release"]'))
            commands = []

            def fake_run(command, **kwargs):
                """记录 configure 命令并导出空数据库。"""
                commands.append(list(command))
                build_dir = Path(command[command.index("-B") + 1])
                build_dir.mkdir(parents=True, exist_ok=True)
                (build_dir / "compile_commands.json").write_text(
                    "[]\n", encoding="utf-8")
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                Builder(cfg).ensure_compile_commands()
        configure = next(cmd for cmd in commands if "-S" in cmd)
        self.assertIn("-DCMAKE_BUILD_TYPE=Release", configure)

    def test_ensure_compile_commands_qmake_passes_configure_args(self):
        # qmake PCH 冲突的推荐解法：-after CONFIG-=precompile_header 原样透传。
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            build_dir = root / "build/audit"
            cfg = load_config_text(
                root,
                QMAKE_TIDY.replace(
                    'target = "demo_app"',
                    'target = "demo_app"\n'
                    'configure_args = ["-after", '
                    '"CONFIG-=precompile_header"]'))
            commands = []

            def fake_run(command, **kwargs):
                """记录 qmake 命令并让 bear 产出空数据库。"""
                commands.append(list(command))
                if command[0] == "/fake/bear":
                    (build_dir / "compile_commands.json").write_text(
                        "[]\n", encoding="utf-8")
                return OK

            def fake_which(name):
                return "/fake/bear" if name == "bear" else None

            with mock.patch("cxx_tools.audit.build.which", side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                Builder(cfg).ensure_compile_commands()
        configure = next(
            cmd for cmd in commands
            if os.path.basename(cmd[0]).lower().startswith("qmake"))
        self.assertIn("-after", configure)
        self.assertIn("CONFIG-=precompile_header", configure)

class TestProjectInputFiles(unittest.TestCase):
    """编译数据库新鲜度比对的输入文件收集（build 模块读取 audit 配置）。"""

    def _config(self, root: Path):
        """加载最小 CMake 工程配置。"""
        prepare_project(root)
        return load_config_text(
            root, '[project]\nname = "demo"\nroot = "."\n'
                  'build_system = "cmake"\nsources = ["src"]\n'
                  '[tidy]\n')

    def test_project_input_files_include_build_entry_and_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            files = {path.resolve() for path in project_input_files(cfg)}
        self.assertIn((root / "CMakeLists.txt").resolve(), files)
        self.assertIn((root / "src" / "a.cpp").resolve(), files)

    def test_project_input_files_skip_glob_excluded_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "src" / "x.generated.cpp", "int x;\n")
            cfg = load_config_text(
                root, '[project]\nname = "demo"\nroot = "."\n'
                      'build_system = "cmake"\nsources = ["src"]\n'
                      'excludes = ["*.generated.cpp"]\n'
                      '[tidy]\n')
            files = {path.resolve() for path in project_input_files(cfg)}
        self.assertNotIn((root / "src" / "x.generated.cpp").resolve(), files)

    def test_project_input_files_skip_build_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._config(root)
            generated = root / "build" / "audit" / "CMakeLists.txt"
            write_text(generated, "project(generated)\n")
            files = {path.resolve() for path in project_input_files(cfg)}
        self.assertNotIn(generated.resolve(), files)

    def test_project_input_files_skip_test_project_build_dir(self):
        # [test_project].build_dir 是构建目录；其下 asan/ubsan 构建产生的
        # 自动生成 *.cmake 不能让编译数据库每次都被判过期（bug-hunt P2-4）。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(
                root,
                '[project]\nname = "demo"\nroot = "."\n'
                'build_system = "cmake"\nsources = ["src"]\n'
                '[tidy]\n[test]\nframework = "ctest"\n'
                '[test_project]\nsource_dir = "tests"\n'
                'build_dir = "out/audit-tests"\n')
            generated = (root / "out" / "audit-tests" / "asan" / "CMakeFiles"
                         / "Makefile.cmake")
            write_text(generated, "# generated\n")
            files = {path.resolve() for path in project_input_files(cfg)}
        self.assertNotIn(generated.resolve(), files)


class TestBuildCommandTimeout(unittest.TestCase):
    """构建命令使用 [project].timeout_sec 超时（bug-hunt P3-3）。"""

    def test_build_commands_pass_configured_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch_executable(root / "build/asan/demo")
            cfg = load_config_text(
                root, CMAKE.replace(
                    'build_dir = "build/audit"',
                    'build_dir = "build/audit"\ntimeout_sec = 120'))
            calls = []

            def fake_run(command, **kwargs):
                calls.append(kwargs)
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                Builder(cfg).run_build("asan")
        self.assertTrue(calls)
        for kwargs in calls:
            self.assertEqual(kwargs.get("timeout"), 120)

    def test_default_timeout_is_used_when_not_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch_executable(root / "build/asan/demo")
            cfg = load_config_text(root, CMAKE)
            calls = []

            def fake_run(command, **kwargs):
                calls.append(kwargs)
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                Builder(cfg).run_build("asan")
        self.assertTrue(calls)
        for kwargs in calls:
            self.assertEqual(kwargs.get("timeout"), cfg.project.timeout_sec)

    def test_compile_db_generation_uses_timeout(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            calls = []

            def fake_run(command, **kwargs):
                calls.append(kwargs)
                return OK

            with mock.patch("cxx_tools.audit.build.which",
                            return_value=None), \
                 mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                # 没有外部生成器时走内置 make -n 解析器，同样要带超时。
                with self.assertRaises(BuildError):
                    Builder(cfg).ensure_compile_commands()
        self.assertTrue(calls)
        for kwargs in calls:
            self.assertEqual(kwargs.get("timeout"), cfg.project.timeout_sec)


if __name__ == "__main__":
    unittest.main()
