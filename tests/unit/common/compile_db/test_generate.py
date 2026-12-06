# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 原生数据库生成、命令构造与生成器编排的用例。"""

import json
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.common import host
from cxx_tools.common.compile_db.database import (load_entries,
                                                  validate_database)
from cxx_tools.common.compile_db.generate import (DatabaseGenerator,
                                                  GeneratorFailure,
                                                  StepOutcome, bear_command,
                                                  cmake_configure_command,
                                                  compiledb_dry_run_command,
                                                  generate_native_database,
                                                  make_tool_name,
                                                  qmake_configure_command,
                                                  run_database_generators)
from cxx_tools.common.process import CommandResult
from tests.support.audit.project import temp_project
from tests.support.common import TempRootCase, temp_root


def _result(stdout="", returncode=0, stderr=""):
    """构造一次 ``make -n -B`` 的替身结果。"""
    return CommandResult(["make", "-n", "-B"], returncode, stdout, stderr, 0.0)


class TestGenerateNativeDatabase(unittest.TestCase):
    """执行 make 干跑、解析并写出原生数据库。"""

    def _run(self, build_dir, result):
        """返回记录 ``run`` 调用参数的桩函数。"""
        calls = []

        def run(command, cwd=None, env=None):
            calls.append((command, cwd, env))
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
        self.assertEqual(
            calls, [(["make", "-n", "-B", "-k"], build_dir,
                     {"LC_ALL": "C", "LANG": "C"})])

    def _sequence_run(self, results):
        """按调用顺序返回不同结果的 ``run`` 桩。

        Args:
            results (list[CommandResult]): 依次返回的结果；调用次数超出时
                重复最后一个。

        Returns:
            tuple[callable, list]: ``run`` 桩与调用记录。
        """
        calls = []

        def run(command, cwd=None, env=None):
            calls.append((list(command), cwd, env))
            index = min(len(calls) - 1, len(results) - 1)
            return results[index]

        return run, calls

    def test_nonzero_returncode_with_parsed_entries_still_succeeds(self):
        """H2：make rc≠0 但 stdout 有完整编译命令时按解析结果生成数据库。"""
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, _calls = self._run(
                build_dir,
                _result("g++ -c ../src/a.cpp\n", returncode=2,
                        stderr="make: *** [all] Error 2\n"))
            generated = generate_native_database(
                "make", build_dir, run, root)
            self.assertTrue(generated.ok)
            self.assertEqual(generated.error, "")
            self.assertEqual(len(generated.entries), 1)
            self.assertEqual(generated.result.returncode, 2)
            self.assertIn("返回码", generated.warning)

    def test_nonzero_returncode_without_entries_reports_stderr(self):
        """H2：rc≠0 且没有可解析条目时仍是 command 失败，detail 带 stderr。"""
        with temp_root() as build_dir:
            run, _calls = self._run(
                build_dir,
                _result("rm -f a.o\n", returncode=2,
                        stderr="make: *** No rule to make target 'x'. Stop.\n"))
            generated = generate_native_database("make", build_dir, run)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "command")
        self.assertIn("No rule to make target", generated.detail)

    def test_qmake_all_target_is_prepared_before_dry_run(self):
        """H1：qmake SUBDIRS 顶层 Makefile 先跑 qmake_all 再干跑（-k）。"""
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            (build_dir / "Makefile").write_text(
                "qmake_all: FORCE\n\t@test -d lib/ || mkdir -p lib/\n",
                encoding="utf-8")
            run, calls = self._sequence_run([
                _result("", 0),
                _result("g++ -c ../src/a.cpp\n"),
            ])
            generated = generate_native_database(
                "make", build_dir, run, root)
        self.assertTrue(generated.ok)
        self.assertEqual(len(generated.entries), 1)
        self.assertEqual(calls[0], (["make", "qmake_all"], build_dir,
                                    {"LC_ALL": "C", "LANG": "C"}))
        self.assertEqual(calls[1], (["make", "-n", "-B", "-k"], build_dir,
                                    {"LC_ALL": "C", "LANG": "C"}))

    def test_makefile_without_qmake_all_target_is_not_prepared(self):
        """CMake 等非 qmake Makefile 没有 qmake_all，不额外执行 make。"""
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            (build_dir / "Makefile").write_text(
                "all:\n\t@echo hi\n", encoding="utf-8")
            run, calls = self._run(
                build_dir, _result("g++ -c ../src/a.cpp\n"))
            generated = generate_native_database(
                "make", build_dir, run, root)
        self.assertTrue(generated.ok)
        self.assertEqual([call[0] for call in calls],
                         [["make", "-n", "-B", "-k"]])

    def test_qmake_all_failure_does_not_abort_dry_run(self):
        """qmake_all 失败（子工程配置缺失等）时仍继续干跑。"""
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            (build_dir / "Makefile").write_text(
                "qmake_all: FORCE\n", encoding="utf-8")
            run, calls = self._sequence_run([
                _result("", 2, "qmake: not found\n"),
                _result("g++ -c ../src/a.cpp\n"),
            ])
            generated = generate_native_database(
                "make", build_dir, run, root)
        self.assertTrue(generated.ok)
        self.assertEqual(len(calls), 2)

    def test_make_runs_with_forced_c_locale(self):
        # D1：递归 make 的目录提示是翻译文案；必须强制 C locale 让解析器
        # 拿到英文 Entering/Leaving（否则中文环境下严格口径丢全部条目）。
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, calls = self._run(
                build_dir, _result("g++ -c ../src/a.cpp\n"))
            generate_native_database("make", build_dir, run, root)
        self.assertEqual(calls[0][2], {"LC_ALL": "C", "LANG": "C"})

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
        with temp_root() as build_dir:
            run, _calls = self._run(
                build_dir, _result("make: *** No targets.\n", returncode=2,
                                   stderr="make: *** No targets.\n"))
            generated = generate_native_database("make", build_dir, run)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "command")

    def test_empty_output_is_reported(self):
        with temp_root() as build_dir:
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


class TestGeneratorSequence(TempRootCase):
    """生成器序列：顺序、失败回退、校验、清理与执行参数。"""

    def setUp(self):
        super().setUp()
        self.build_dir = self.root
        self.database = self.build_dir / "compile_commands.json"
        self.calls = []
        # 校验通过的条目要求 file 真实存在；生成器"成功"还必须非空。
        self.source = self.root / "a.cpp"
        self.source.write_text("int a;\n", encoding="utf-8")

    def _ok(self, command, **kwargs):
        """记录调用并返回成功结果。"""
        self.calls.append((list(command), kwargs))
        return CommandResult(list(command), 0, "", "", 0.0)

    def _failing(self, command, **kwargs):
        """记录调用并返回失败结果。"""
        self.calls.append((list(command), kwargs))
        return CommandResult(list(command), 1, "", "boom", 0.0)

    def _valid_text(self):
        """返回一条能通过 ``validate_database`` 的数据库文本。"""
        return json.dumps([{
            "directory": str(self.root),
            "file": "a.cpp",
            "command": "g++ -c a.cpp",
        }])

    def _write(self, text=None):
        """写当前数据库；默认写一条非空且校验通过的记录。"""
        self.database.write_text(
            self._valid_text() if text is None else text, encoding="utf-8")

    def _recording_run(self):
        """返回"记录调用并写出数据库"的 run 桩。"""
        def run(command, **kwargs):
            self.calls.append((list(command), kwargs))
            self._write()
            return CommandResult(list(command), 0, "", "", 0.0)

        return run

    def _cmake_then_native(self):
        """返回 cmake → native 两个命令式生成器。"""
        return [
            DatabaseGenerator(name="cmake", command=("cmake",),
                              cwd=self.build_dir),
            DatabaseGenerator(name="native", command=("make",),
                              cwd=self.build_dir),
        ]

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
                self._write()
            return self._ok(command, **kwargs)

        outcome = run_database_generators(
            self._cmake_then_native(),
            self.build_dir, run, validate=validate_database)
        self.assertEqual(outcome.generator, "native")
        self.assertEqual(outcome.failures[0].generator, "cmake")
        self.assertEqual(outcome.failures[0].error, "invalid")
        self.assertIn("无法按 UTF-8", outcome.failures[0].detail)

    def test_empty_generated_database_falls_back_to_next_generator(self):
        """H3：生成器写出的空库 [] 不算成功，必须回退下一个生成器。"""

        def run(command, **kwargs):
            if command[0] == "compiledb":
                self._write("[]")
            else:
                self._write()
            return self._ok(command, **kwargs)

        outcome = run_database_generators(
            [DatabaseGenerator(name="compiledb", command=("compiledb",),
                               cwd=self.build_dir),
             DatabaseGenerator(name="native", command=("make",),
                               cwd=self.build_dir)],
            self.build_dir, run, validate=validate_database)
        self.assertEqual(outcome.generator, "native")
        self.assertEqual(outcome.failures[0].generator, "compiledb")
        self.assertEqual(outcome.failures[0].error, "empty")
        self.assertIn("空", outcome.failures[0].detail)

    def test_empty_generated_database_from_callback_is_empty_failure(self):
        """H3：回调式生成器（如原生解析器）写空库同样是 empty 失败。"""

        def attempt():
            self._write("[]")
            return StepOutcome(True, entries=0)

        outcome = run_database_generators(
            [DatabaseGenerator(name="native", attempt=attempt)],
            self.build_dir, self._ok)
        self.assertIsNone(outcome.database)
        self.assertEqual(outcome.failures[0].error, "empty")

    def test_empty_database_is_rejected_without_validator(self):
        """H3：没有 validate 的调用方也不能把空库当成功。"""

        def run(command, **kwargs):
            self._write("[]")
            return self._ok(command, **kwargs)

        outcome = run_database_generators(
            [DatabaseGenerator(name="compiledb", command=("compiledb",),
                               cwd=self.build_dir)],
            self.build_dir, run)
        self.assertIsNone(outcome.database)
        self.assertEqual(outcome.failures[0].error, "empty")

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
        run = self._recording_run()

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
        run = self._recording_run()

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
                self._cmake_then_native(),
                self.build_dir, run, on_failure=fail)
        self.assertEqual(calls, ["cmake"])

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
