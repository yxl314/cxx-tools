# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 原生数据库生成、命令构造与生成器编排的用例。"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.common import host
from cxx_tools.common.compile_db import (DatabaseGenerator,
                                         GeneratorFailure, StepOutcome,
                                         bear_command, cmake_configure_command,
                                         compiledb_dry_run_command,
                                         generate_native_database,
                                         load_entries, make_tool_name,
                                         qmake_configure_command,
                                         run_database_generators,
                                         validate_database)
from cxx_tools.common.process import CommandResult
from tests.support.audit.project import temp_project


def _result(stdout="", returncode=0, stderr=""):
    """构造一次 ``make -n -B`` 的替身结果。"""
    return CommandResult(["make", "-n", "-B"], returncode, stdout, stderr, 0.0)


class TestGenerateNativeDatabase(unittest.TestCase):
    """执行 make 干跑、解析并写出原生数据库。"""

    def _run(self, build_dir, result):
        """返回记录 ``run`` 调用参数的桩函数。"""
        calls = []

        def run(command, cwd=None):
            calls.append((command, cwd))
            return result

        return run, calls

    def test_strict_mode_writes_parsed_database(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, calls = self._run(
                build_dir, _result("g++ -c ../src/a.cpp\n"))
            generated = generate_native_database(
                "make", build_dir, run, root)
            self.assertTrue(generated.ok)
            self.assertEqual(generated.error, "")
            self.assertEqual(len(generated.entries), 1)
            self.assertEqual(generated.database,
                             build_dir / "compile_commands.json")
            self.assertEqual(load_entries(generated.database),
                             generated.entries)
        self.assertEqual(calls, [(["make", "-n", "-B"], build_dir)])

    def test_loose_mode_keeps_source_spelling(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, _calls = self._run(
                build_dir, _result("g++ -c -o a.o src/a.cpp\n"))
            generated = generate_native_database(
                "make", build_dir, run, root, mode="loose")
        self.assertTrue(generated.ok)
        self.assertEqual(generated.entries[0]["file"], "src/a.cpp")

    def test_command_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_dir = Path(tmp)
            run, _calls = self._run(
                build_dir, _result("make: *** No targets.\n", returncode=2,
                                   stderr="make: *** No targets.\n"))
            generated = generate_native_database("make", build_dir, run)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "command")

    def test_empty_output_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_dir = Path(tmp)
            run, _calls = self._run(build_dir, _result(""))
            generated = generate_native_database("make", build_dir, run)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "empty")

    def test_write_failure_is_reported(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, _calls = self._run(
                build_dir, _result("g++ -c ../src/a.cpp\n"))
            with mock.patch(
                    "cxx_tools.common.compile_db.generate.write_database",
                    side_effect=OSError("disk full")):
                generated = generate_native_database(
                    "make", build_dir, run, root)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "write")
        self.assertEqual(generated.detail, "disk full")
        self.assertEqual(len(generated.entries), 1)


class TestMakeToolName(unittest.TestCase):
    """本平台实际使用的 make 工具名。"""

    def test_posix_default_keeps_make(self):
        with mock.patch.object(host, "is_windows", return_value=False):
            self.assertEqual(make_tool_name("make"), "make")

    def test_explicit_name_is_kept(self):
        with mock.patch.object(host, "is_windows", return_value=True):
            self.assertEqual(make_tool_name("ninja"), "ninja")

    def test_windows_default_resolves_platform_make(self):
        with mock.patch.object(host, "is_windows", return_value=True), \
                mock.patch.object(host, "default_make",
                                  return_value="mingw32-make"):
            self.assertEqual(make_tool_name("make"), "mingw32-make")


class TestCommandConstruction(unittest.TestCase):
    """外部工具命令构造：参数顺序是对外调用契约。"""

    def test_cmake_minimal_command(self):
        self.assertEqual(
            cmake_configure_command("cmake", "/root", "/build"),
            ["cmake", "-S", "/root", "-B", "/build"])

    def test_cmake_parameter_order(self):
        command = cmake_configure_command(
            "cmake", "/root", "/build", build_type="Debug",
            compiler="clang++", export_commands=True, flags=["-g", "-O0"],
            ldflags=["-lm"], extra=["-DFOO=1"])
        self.assertEqual(command, [
            "cmake", "-S", "/root", "-B", "/build",
            "-DCMAKE_BUILD_TYPE=Debug",
            "-DCMAKE_CXX_COMPILER=clang++",
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
            "-DCMAKE_CXX_FLAGS=-g -O0",
            "-DCMAKE_EXE_LINKER_FLAGS=-lm",
            "-DFOO=1",
        ])

    def test_qmake_project_first_keeps_audit_order(self):
        self.assertEqual(
            qmake_configure_command(
                "qmake", "/root/demo.pro",
                arguments=["QMAKE_CXX=clang++", "TARGET=demo"]),
            ["qmake", "/root/demo.pro", "QMAKE_CXX=clang++", "TARGET=demo"])

    def test_qmake_arguments_before_project_keeps_standardize_order(self):
        self.assertEqual(
            qmake_configure_command(
                "qmake", "/root/demo.pro",
                arguments=["-after", "CONFIG-=precompile_header"],
                project_first=False),
            ["qmake", "-after", "CONFIG-=precompile_header",
             "/root/demo.pro"])

    def test_compiledb_dry_run_command_uses_latest_make_subcommand(self):
        self.assertEqual(
            compiledb_dry_run_command("compiledb", "make"),
            ["compiledb", "-n", "-f", "make", "-c", "make"])

    def test_bear_command_passes_make_arguments_after_double_dash(self):
        self.assertEqual(
            bear_command("bear", "make", make_arguments=["-B", "-j8"]),
            ["bear", "--", "make", "-B", "-j8"])
        self.assertEqual(bear_command("bear", "make"),
                         ["bear", "--", "make"])


class TestGeneratorSequence(unittest.TestCase):
    """生成器序列：顺序、失败回退、校验、清理与执行参数。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.build_dir = Path(self._tmp.name)
        self.database = self.build_dir / "compile_commands.json"
        self.calls = []

    def tearDown(self):
        self._tmp.cleanup()

    def _ok(self, command, **kwargs):
        """记录调用并返回成功结果。"""
        self.calls.append((list(command), kwargs))
        return CommandResult(list(command), 0, "", "", 0.0)

    def _failing(self, command, **kwargs):
        """记录调用并返回失败结果。"""
        self.calls.append((list(command), kwargs))
        return CommandResult(list(command), 1, "", "boom", 0.0)

    def _write(self, text="[]"):
        """写当前数据库。"""
        self.database.write_text(text, encoding="utf-8")

    def test_stops_at_first_success(self):
        executed = []

        def run(command, **kwargs):
            executed.append(command[0])
            if command[0] == "first":
                self._write()
                return CommandResult(list(command), 0, "", "", 0.0)
            raise AssertionError("第一个生成器成功后不应继续")

        outcome = run_database_generators(
            [DatabaseGenerator(name="first", command=("first",),
                               cwd=self.build_dir),
             DatabaseGenerator(name="second", command=("second",),
                               cwd=self.build_dir)],
            self.build_dir, run, validate=validate_database)
        self.assertEqual(outcome.generator, "first")
        self.assertEqual(outcome.database, self.database)
        self.assertEqual(outcome.failures, [])
        self.assertEqual(executed, ["first"])

    def test_command_failure_falls_back_to_next_generator(self):
        failures = []

        def assert_failure(failure):
            failures.append(failure)

        def run(command, **kwargs):
            if command[0] == "bad":
                return self._failing(command, **kwargs)
            self._write("[{\"fin\": 1}]")
            return self._ok(command, **kwargs)

        outcome = run_database_generators(
            [DatabaseGenerator(name="bad", command=("bad",),
                               cwd=self.build_dir),
             DatabaseGenerator(name="good", command=("good",),
                               cwd=self.build_dir)],
            self.build_dir, run, on_failure=assert_failure)
        self.assertEqual(outcome.generator, "good")
        self.assertEqual(len(failures), 1)
        self.assertEqual(
            (failures[0].generator, failures[0].error, failures[0].detail),
            ("bad", "command", "boom"))

    def test_missing_database_falls_back_and_callback_records_entries(self):
        def run(command, **kwargs):
            return self._ok(command, **kwargs)

        def attempt():
            self._write()
            return StepOutcome(True, entries=2)

        outcome = run_database_generators(
            [DatabaseGenerator(name="cmake", command=("cmake",), cwd=self.build_dir),
             DatabaseGenerator(name="native", attempt=attempt)],
            self.build_dir, run)
        self.assertEqual(outcome.generator, "native")
        self.assertEqual(outcome.entries, 2)
        self.assertEqual(
            [(failure.generator, failure.error, failure.detail)
             for failure in outcome.failures],
            [("cmake", "missing", str(self.database))])

    def test_invalid_database_is_rejected_then_next_generator_wins(self):
        def run(command, **kwargs):
            if command[0] == "cmake":
                self._write("not json")
            else:
                self._write("[]")
            return self._ok(command, **kwargs)

        outcome = run_database_generators(
            [DatabaseGenerator(name="cmake", command=("cmake",),
                               cwd=self.build_dir),
             DatabaseGenerator(name="native", command=("make",),
                               cwd=self.build_dir)],
            self.build_dir, run, validate=validate_database)
        self.assertEqual(outcome.generator, "native")
        self.assertEqual(outcome.failures[0].generator, "cmake")
        self.assertEqual(outcome.failures[0].error, "invalid")
        self.assertIn("无法按 UTF-8", outcome.failures[0].detail)

    def test_callback_failure_keeps_error_category(self):
        def attempt():
            return StepOutcome(False, error="empty", detail="没有编译命令")

        outcome = run_database_generators(
            [DatabaseGenerator(name="native", attempt=attempt)],
            self.build_dir, self._ok)
        self.assertIsNone(outcome.database)
        self.assertEqual(outcome.failures,
                         [GeneratorFailure("native", "empty", "没有编译命令")])

    def test_callback_success_without_database_is_missing(self):
        outcome = run_database_generators(
            [DatabaseGenerator(name="native",
                               attempt=lambda: StepOutcome(True, entries=3))],
            self.build_dir, self._ok)
        self.assertIsNone(outcome.database)
        self.assertEqual(outcome.failures[0].error, "missing")

    def test_discard_existing_removes_stale_database_before_attempts(self):
        self._write("stale")
        seen = []

        def attempt():
            seen.append(self.database.exists())
            return StepOutcome(False, error="command")

        run_database_generators(
            [DatabaseGenerator(name="native", attempt=attempt)],
            self.build_dir, self._ok, discard_existing=True)
        self.assertEqual(seen, [False])
        self.assertFalse(self.database.exists())

    def test_without_discard_existing_stale_database_kept(self):
        self._write("stale")
        run_database_generators(
            [DatabaseGenerator(name="native",
                               attempt=lambda: StepOutcome(False, error="command"))],
            self.build_dir, self._ok)
        self.assertTrue(self.database.exists())

    def test_command_cwd_env_timeout_are_passed(self):
        def run(command, **kwargs):
            self.calls.append((list(command), kwargs))
            self._write()
            return CommandResult(list(command), 0, "", "", 0.0)

        run_database_generators(
            [DatabaseGenerator(name="gen", command=("tool", "arg"),
                               cwd=Path("/work"), env={"CC": "clang"},
                               timeout=7)],
            self.build_dir, run)
        self.assertEqual(self.calls, [(["tool", "arg"],
                                       {"cwd": Path("/work"),
                                        "env": {"CC": "clang"},
                                        "timeout": 7})])

    def test_default_cwd_is_build_dir_and_optional_kwargs_omitted(self):
        def run(command, **kwargs):
            self.calls.append((list(command), kwargs))
            self._write()
            return CommandResult(list(command), 0, "", "", 0.0)

        run_database_generators(
            [DatabaseGenerator(name="gen", command=("tool",))],
            self.build_dir, run)
        self.assertEqual(self.calls, [(["tool"], {"cwd": self.build_dir})])

    def test_on_attempt_and_on_failure_run_in_real_order(self):
        events = []

        def run(command, **kwargs):
            events.append("run:" + command[0])
            return CommandResult(list(command), 1, "", "boom", 0.0)

        outcome = run_database_generators(
            [DatabaseGenerator(name="first", command=("one",),
                               cwd=self.build_dir,
                               on_attempt=lambda: events.append("before:one")),
             DatabaseGenerator(name="second", command=("two",),
                               cwd=self.build_dir,
                               on_attempt=lambda: events.append("before:two"))],
            self.build_dir, run,
            on_failure=lambda failure: events.append("fail:" + failure.generator))
        self.assertEqual(events, ["before:one", "run:one", "fail:first",
                                  "before:two", "run:two", "fail:second"])
        self.assertEqual([failure.generator for failure in outcome.failures],
                         ["first", "second"])

    def test_on_failure_can_abort_sequence(self):
        calls = []

        class Abort(Exception):
            """模拟 cmake 配置失败升级成工具异常。"""

        def run(command, **kwargs):
            calls.append(command[0])
            return CommandResult(list(command), 1, "", "boom", 0.0)

        def fail(failure):
            raise Abort(failure.generator)

        with self.assertRaises(Abort):
            run_database_generators(
                [DatabaseGenerator(name="cmake", command=("cmake",),
                                   cwd=self.build_dir),
                 DatabaseGenerator(name="native", command=("make",),
                                   cwd=self.build_dir)],
                self.build_dir, run, on_failure=fail)
        self.assertEqual(calls, ["cmake"])

    def test_custom_database_path(self):
        database = self.build_dir / "custom" / "db.json"

        def run(command, **kwargs):
            database.parent.mkdir(parents=True, exist_ok=True)
            database.write_text("[]", encoding="utf-8")
            return CommandResult(list(command), 0, "", "", 0.0)

        outcome = run_database_generators(
            [DatabaseGenerator(name="gen", command=("tool",),
                               cwd=self.build_dir)],
            self.build_dir, run, database=database)
        self.assertEqual(outcome.database, database)

    def test_no_generators_is_not_an_error(self):
        outcome = run_database_generators([], self.build_dir, self._ok)
        self.assertIsNone(outcome.database)
        self.assertEqual(outcome.failures, [])


class TestDatabaseGeneratorValidation(unittest.TestCase):
    """生成器必须有且只有一个执行来源。"""

    def test_requires_exactly_one_source(self):
        with self.assertRaises(ValueError):
            DatabaseGenerator(name="none")
        with self.assertRaises(ValueError):
            DatabaseGenerator(name="both", command=("tool",),
                              attempt=lambda: StepOutcome(True))


if __name__ == "__main__":
    unittest.main()
