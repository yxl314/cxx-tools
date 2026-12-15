# -*- coding: utf-8 -*-
"""``cxx_tools.audit.build`` 的单元测试（构建命令全部用替身，不启动真实工具）。"""

import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.audit.build import (Builder, _drop_missing_external_include_dirs,
                                   project_input_files)
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.compile_db.database import (load_entries,
                                                  validate_database)
from cxx_tools.common.process import CommandResult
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


def _write_compile_db(path, root):
    """写一份非空的最小合法编译数据库。

    生成器判定成功要求数据库非空且条目有效（空数组 ``[]`` 会被当作生成失败
    回退），因此假生成器必须写出真实条目而不是空数组。

    Args:
        path (str | Path): 数据库路径。
        root (Path): 项目根目录（条目里的 directory 基准）。
    """
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps([{
        "directory": str(root),
        "file": str(root / "src" / "a.cpp"),
        "command": "c++ -c src/a.cpp",
    }], ensure_ascii=False), encoding="utf-8")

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

    def test_builder_run_build_rejects_output_outside_root_at_runtime(self):
        # 绕过预检直接调用 Builder：复制产物前二次校验 output 边界。
        with temp_project() as root:
            _touch_executable(root / "build/asan/demo")
            cfg = load_config_text(root, CMAKE)
            broken = dataclasses.replace(
                cfg, asan=dataclasses.replace(
                    cfg.asan, output=root.parent / "runtime-asan-bin"))
            with mock.patch("cxx_tools.audit.build.run_command",
                            return_value=OK):
                with self.assertRaises(BuildError) as raised:
                    Builder(broken).run_build("asan")
            self.assertFalse((root.parent / "runtime-asan-bin").exists())
        self.assertIn("outside project root", str(raised.exception))

    def test_builder_run_build_rejects_output_overwriting_source_at_runtime(self):
        with temp_project() as root:
            _touch_executable(root / "build/asan/demo")
            source = root / "src" / "a.cpp"
            original = source.read_text(encoding="utf-8")
            cfg = load_config_text(root, CMAKE)
            broken = dataclasses.replace(
                cfg, asan=dataclasses.replace(cfg.asan, output=source))
            with mock.patch("cxx_tools.audit.build.run_command",
                            return_value=OK):
                with self.assertRaises(BuildError) as raised:
                    Builder(broken).run_build("asan")
            self.assertEqual(source.read_text(encoding="utf-8"), original)
        self.assertIn("must not overwrite", str(raised.exception))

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

    def test_builder_run_build_gcc_default_flags_exclude_clang_only_option(self):
        # 预检与运行期一致：g++ 的默认 ASan 参数不能带 clang 专属选项。
        with temp_project() as root:
            _touch_executable(root / "build/asan/demo")
            cfg = load_config_text(root, CMAKE.replace(
                'build_dir = "build/asan"',
                'build_dir = "build/asan"\ncompiler = "g++"'))
            commands = []

            def fake_run(command, **kwargs):
                commands.append(list(command))
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                Builder(cfg).run_build("asan")
        configure = next(cmd for cmd in commands if "-S" in cmd)
        cxx_flags = next(item for item in configure
                         if item.startswith("-DCMAKE_CXX_FLAGS="))
        self.assertNotIn("use-after-return", cxx_flags)
        self.assertIn("-fsanitize=address", cxx_flags)

    def test_builder_run_build_gcc_clang_only_flags_raise_before_commands(self):
        # 绕过预检直接调用构建器：g++ + clang 专属参数报可操作构建错误，
        # 不把 cmake 的 unrecognized command-line option 原样抛出。
        with temp_project() as root:
            _touch_executable(root / "build/asan/demo")
            cfg = load_config_text(root, CMAKE.replace(
                'build_dir = "build/asan"',
                'build_dir = "build/asan"\ncompiler = "g++"\n'
                'cxxflags = ["-fsanitize=address", '
                '"-fsanitize-address-use-after-return=always"]'))
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=AssertionError("不应执行构建命令")):
                with self.assertRaises(BuildError) as raised:
                    Builder(cfg).run_build("asan")
        message = str(raised.exception)
        self.assertIn("-fsanitize-address-use-after-return=always", message)
        self.assertIn("g++", message)

    def test_builder_run_build_gcc_ubsan_extension_check_raises(self):
        with temp_project() as root:
            _touch_executable(root / "build/ubsan/demo")
            cfg = load_config_text(root, UBSAN.replace(
                'checks = ["undefined", "integer"]',
                'checks = ["undefined", "integer"]\ncompiler = "g++"'))
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=AssertionError("不应执行构建命令")):
                with self.assertRaises(BuildError) as raised:
                    Builder(cfg).run_build("ubsan")
        self.assertIn("integer", str(raised.exception))

    def test_builder_build_tests_gcc_clang_only_flags_raise_before_commands(self):
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE.replace(
                'build_dir = "build/asan"',
                'build_dir = "build/asan"\ncompiler = "g++"\n'
                'cxxflags = ["-fsanitize=address", '
                '"-fsanitize-address-use-after-return=always"]'))
            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=AssertionError("不应执行构建命令")):
                with self.assertRaises(BuildError):
                    Builder(cfg).build_tests("asan")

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
        # 显式数据库仍严格拒绝，但要给出 Windows Qt/qmake 的 VULKAN_SDK 提示。
        self.assertIn("VULKAN_SDK", str(context.exception))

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
                    # 路径按命令行规则加引号：Windows 的临时目录常含空格
                    # （D:\\Program Files\\...），未加引号的 command 字段会被
                    # 空白截断，测试就依赖平台的临时路径形态（win11 回归）。
                    bad = [{
                        "directory": str(root),
                        "file": str(source),
                        "command": 'c++ -Iæ¡\x8cé\x9d¢ -c "{0}"'.format(source),
                    }]
                    (build_dir / "compile_commands.json").write_text(
                        json.dumps(bad, ensure_ascii=False), encoding="utf-8")
                    return OK
                if "-n" in command and "-B" in command:
                    return CommandResult(
                        list(command), 0,
                        'g++ -c -o a.o "{0}"\n'.format(source.as_posix()),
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

    def test_fallback_failure_message_does_not_claim_encoding_damage(self):
        # cmake 数据库只有"条目 file 不存在"问题时，回退也失败的错误信息只能
        # 报该结构问题，不能顺带说"编码损坏"（win11 回归：诊断信息误导）。
        with temp_project() as root:
            cfg = load_config_text(root, CMAKE_GENERATE_DB)
            build_dir = root / "build" / "audit"

            def fake_run(command, **kwargs):
                if "-S" in command:
                    build_dir.mkdir(parents=True, exist_ok=True)
                    (build_dir / "compile_commands.json").write_text(
                        json.dumps([{
                            "directory": str(root),
                            "file": str(root / "src" / "missing.cpp"),
                            "arguments": ["c++", "-c", "src/missing.cpp"],
                        }], ensure_ascii=False), encoding="utf-8")
                    return OK
                if "-n" in command and "-B" in command:
                    return CommandResult(list(command), 0, "rm -f a.o\n", "", 0.0)
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                with self.assertRaises(BuildError) as context:
                    Builder(cfg).ensure_compile_commands()
        message = str(context.exception)
        self.assertIn("file 不存在", message)
        self.assertNotIn("编码损坏", message)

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
                        'g++ -c -o a.o "{0}"\n'.format(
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
                    _write_compile_db(database, root)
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
                    _write_compile_db(database, root)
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
                _write_compile_db(build_dir / "compile_commands.json", root)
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
            commands = []

            def fake_run(command, **kwargs):
                """记录 qmake/make 命令并生成假产物。

                用例把 host.is_windows 固定为 False（避免触发 Windows qmake
                mkspec 适配），因此 make 名不能按真实平台推断；按"非 qmake
                即 make"区分，跨平台稳定。
                """
                commands.append(list(command))
                if command[0] != cfg.project.qmake:
                    _touch_executable(root / "build/debug/demo_app")
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run), \
                 mock.patch("cxx_tools.audit.build.host.is_windows",
                            return_value=False):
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
                    _write_compile_db(
                        build_dir / "compile_commands.json", root)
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
                    _write_compile_db(
                        build_dir / "compile_commands.json", root)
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
                _write_compile_db(build_dir / "compile_commands.json", root)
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
                """记录 configure 命令并导出编译数据库。"""
                commands.append(list(command))
                build_dir = Path(command[command.index("-B") + 1])
                _write_compile_db(
                    build_dir / "compile_commands.json", root)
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
                """记录 qmake 命令并让 bear 产出编译数据库。"""
                commands.append(list(command))
                if command[0] == "/fake/bear":
                    _write_compile_db(
                        build_dir / "compile_commands.json", root)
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

class TestQmakeWindowsCompilerAdaptation(unittest.TestCase):
    """Windows qmake + clang 自动适配 win32-g++ mkspec（bug-hunt A-3）。"""

    def _run_debug(self, root, *, spec="win32-g++", gxx="/fake/g++"):
        """在 mock 的 Windows 环境里跑一次 qmake debug 构建。"""
        write_text(root / "demo.pro", "TEMPLATE = app\n")
        cfg = load_config_text(root, QMAKE)
        commands = []

        def fake_run(command, **kwargs):
            """按命令类型应答 qmake 查询/配置与 make 构建。"""
            commands.append(list(command))
            if command[0] == cfg.project.qmake:
                if "-query" in command:
                    return CommandResult(command, 0, spec + "\n", "", 0.0)
                return OK
            _touch_executable(root / "build/debug/demo_app")
            return OK

        builder = Builder(cfg)
        with mock.patch("cxx_tools.audit.build.run_command",
                        side_effect=fake_run), \
             mock.patch("cxx_tools.audit.build.host.is_windows",
                        return_value=True), \
             mock.patch("cxx_tools.audit.build.which", return_value=gxx):
            found = builder.run_build("debug")
        return found, commands, builder

    def test_win32_gcc_mkspec_falls_back_to_gxx(self):
        with temp_project() as root:
            found, commands, builder = self._run_debug(root)
        self.assertEqual(found, root / "build/debug/demo_app")
        configured = [cmd for cmd in commands
                      if any(item.startswith("QMAKE_CXX=") for item in cmd)]
        self.assertTrue(configured, commands)
        self.assertTrue(any("QMAKE_CXX=/fake/g++" in cmd for cmd in configured))
        self.assertTrue(any("win32-g++" in note for note in builder.build_notes))

    def test_non_gcc_mkspec_keeps_configured_clang(self):
        # win32-clang-msvc 之类 mkspec 不注入 GCC 专属参数，保持用户选择。
        with temp_project() as root:
            _found, commands, builder = self._run_debug(
                root, spec="win32-clang-msvc")
        configured = [cmd for cmd in commands
                      if any(item.startswith("QMAKE_CXX=") for item in cmd)]
        self.assertTrue(any("QMAKE_CXX=clang++" in cmd for cmd in configured))
        self.assertEqual(builder.build_notes, [])

    def test_missing_gxx_raises_actionable_error(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, QMAKE)

            def fake_run(command, **kwargs):
                """qmake 查询返回 win32-g++。"""
                if "-query" in command:
                    return CommandResult(command, 0, "win32-g++\n", "", 0.0)
                return OK

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run), \
                 mock.patch("cxx_tools.audit.build.host.is_windows",
                            return_value=True), \
                 mock.patch("cxx_tools.audit.build.which", return_value=None):
                with self.assertRaises(BuildError) as raised:
                    Builder(cfg).run_build("debug")
        message = str(raised.exception)
        self.assertIn("win32-g++", message)
        self.assertIn("g++", message)
        self.assertIn("compiler", message)


class TestGeneratedDatabaseSanitization(unittest.TestCase):
    """自动生成/复用的数据库会剔除项目根外不存在的 -I（bug-hunt A-4）。"""

    def test_missing_external_include_is_dropped_and_db_becomes_valid(self):
        with temp_project() as root:
            (root / "include").mkdir()
            outside = root.parent / "missing-outside-header-dir-xyz"
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": "src/a.cpp",
                # 路径加引号：Windows 临时目录含空格，未加引号的 command
                # 会被空白截断（removed 只得到 "D:\\Program"）。
                "command": 'g++ -I"{0}" -isystem "{0}" -Iinclude '
                           '-c src/a.cpp'.format(outside),
            }], ensure_ascii=False), encoding="utf-8")
            removed = _drop_missing_external_include_dirs(path, root)
            data = load_entries(path)
        self.assertEqual(removed, [str(outside)])
        self.assertNotIn(str(outside), json.dumps(data))
        self.assertEqual(data[0]["arguments"],
                         ["g++", "-Iinclude", "-c", "src/a.cpp"])

    def test_chinese_include_dir_is_not_treated_as_mojibake(self):
        # 真实中文路径（Windows 用户名/临时目录常见）不能被当成 latin-1
        # 乱码：只有 UTF-8 被按 cp1252 解码留下的字节特征才该判损坏。
        with temp_project() as root:
            include = root / "桌面" / "include"
            include.mkdir(parents=True)
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": ["g++", "-I", str(include),
                              "-c", "src/a.cpp"],
            }], ensure_ascii=False), encoding="utf-8")
            removed = _drop_missing_external_include_dirs(path, root)
            problems = validate_database(path)
        self.assertEqual(removed, [])
        self.assertEqual(problems, [])

    def test_quoted_include_with_spaces_is_removed_as_single_path(self):
        # 命令串切分契约：含空格的 -I 路径在 command 字段里按命令行规则加
        # 引号时，必须整体作为一个参数被识别与剔除，不能按空白截断成
        # "D:\\Program" 这类残片（win11 临时目录含空格时暴露）。
        with temp_project() as root:
            outside = root.parent / "missing dir" / "with spaces"
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": "src/a.cpp",
                "command": 'g++ -I"{0}" -c src/a.cpp'.format(outside),
            }], ensure_ascii=False), encoding="utf-8")
            removed = _drop_missing_external_include_dirs(path, root)
            data = load_entries(path)
        self.assertEqual(removed, [str(outside)])
        self.assertEqual(data[0]["arguments"], ["g++", "-c", "src/a.cpp"])

    def test_missing_include_inside_project_is_kept(self):
        with temp_project() as root:
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": "src/a.cpp",
                "arguments": ["g++", "-Igone-inside", "-c", "src/a.cpp"],
            }]), encoding="utf-8")
            removed = _drop_missing_external_include_dirs(path, root)
            data = load_entries(path)
        self.assertEqual(removed, [])
        # 项目根内缺失目录留给校验层报出，不能悄悄吞掉。
        self.assertIn("-Igone-inside", json.dumps(data))

    def test_existing_include_dirs_are_untouched(self):
        with temp_project() as root:
            (root / "include").mkdir()
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": "src/a.cpp",
                "arguments": ["g++", "-Iinclude", "-c", "src/a.cpp"],
            }]), encoding="utf-8")
            before = path.read_text(encoding="utf-8")
            removed = _drop_missing_external_include_dirs(path, root)
            after = path.read_text(encoding="utf-8")
        self.assertEqual(removed, [])
        self.assertEqual(before, after)

    def test_existing_auto_db_with_missing_external_include_is_repaired(self):
        with temp_project() as root:
            outside = root.parent / "missing-vulkan-include-xyz"
            db = write_text(root / "build" / "audit" /
                            "compile_commands.json", json.dumps([{
                                "directory": str(root),
                                "file": str(root / "src" / "a.cpp"),
                                "arguments": ["g++", "-I" + str(outside),
                                              "-c", "src/a.cpp"],
                            }]))
            cfg = load_config_text(
                root, CMAKE_GENERATE_DB.replace(
                    "[tidy]\n", "[tidy]\ndb_stale_policy = \"ignore\"\n"))
            builder = Builder(cfg)
            path = builder.ensure_compile_commands()
            data = load_entries(path)
        self.assertEqual(path, db)
        self.assertNotIn(str(outside), json.dumps(data))
        self.assertTrue(any("已剔除" in note
                            for note in builder.compile_db_notes),
                        builder.compile_db_notes)

    def test_include_dir_with_nul_byte_is_dropped_without_crash(self):
        # 损坏的编译数据库条目可能带 NUL（json 的 \u0000）：Path.resolve()
        # 对这类值抛 ValueError，旧实现让 traceback 穿透 cxx-audit。修复后
        # 按"项目根外不存在的 -I"剔除并写出可用数据库（bug-hunt 2026-12-15）。
        with temp_project() as root:
            # 用项目根之外、带 NUL 的绝对路径：POSIX 与 Windows 上都是
            # 绝对路径（Windows 会补当前盘符），removed 样例才可跨平台比较。
            bad = str(root.parent / "missing-header-dir\u0000include")
            path = root / "compile_commands.json"
            path.write_text(json.dumps([{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": ["g++", "-I", bad, "-c", "src/a.cpp"],
            }]), encoding="utf-8")
            removed = _drop_missing_external_include_dirs(path, root)
            data = load_entries(path)
            problems = validate_database(path)
        self.assertEqual(removed, [bad])
        self.assertNotIn(bad, json.dumps(data))
        self.assertEqual(data[0]["arguments"], ["g++", "-c", "src/a.cpp"])
        self.assertEqual(problems, [])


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
