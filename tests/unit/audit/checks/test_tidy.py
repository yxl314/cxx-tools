# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.tidy`` 的单元测试（run_command/which 全部用替身）。"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.checks.tidy import (framework_compat_advice,
                                   resolve_clang_tidy, run_tidy)
# 私有函数直接测：PCH 判定规则来自实测构建形态，逐条覆盖比只走 run_tidy 清晰。
from cxx_tools.audit.checks.tidy import (_compile_db_files,
                                   _is_inside_project,
                                   _is_pch_include,
                                   _prepare_tidy_compile_db)
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.errors import ConfigError
from cxx_tools.common.process import CommandResult
from tests.support.audit.project import load_config_text, prepare_project, write_text

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = true
compile_commands = "compile_commands.json"
fail_on_warnings = {fail_on_warnings}

[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
"""


def _prepare(root, fail_on_warnings=True):
    """准备带编译数据库的最小工程并返回配置。"""
    prepare_project(root)
    entry = [{
        "directory": str(root),
        "file": str(root / "src" / "a.cpp"),
        "command": "c++ -c src/a.cpp",
    }]
    write_text(root / "compile_commands.json", json.dumps(entry))
    return load_config_text(
        root, BASE.format(fail_on_warnings=str(fail_on_warnings).lower()))


def _result(output, returncode=0):
    """构造 clang-tidy 执行结果。"""
    return CommandResult(["clang-tidy"], returncode, output, "", 0.0)


def _framework_errors(count, header="/opt/qt-5.6.3/include/QtCore/qflags.h"):
    """构造 count 条位于框架头文件的 parse/undeclared 类 error。"""
    return "\n".join(
        "{0}:{1}:5: error: invalid operands to binary expression "
        "('QFlags<X>' and 'int')".format(header, 10 + index)
        for index in range(count))


def _source_errors(count):
    """构造 count 条位于项目源码的普通 error。"""
    return "\n".join(
        "src/a.cpp:{0}:5: error: use of undeclared identifier 'missing'"
        .format(10 + index) for index in range(count))


class TestTidy(unittest.TestCase):
    """clang-tidy 结果判定。"""

    def _run(self, root, result, fail_on_warnings=True):
        """在替身下运行一次 tidy。"""
        cfg = _prepare(root, fail_on_warnings)
        with mock.patch("cxx_tools.audit.checks.tidy.which",
                        return_value="/fake/clang-tidy"), \
             mock.patch("cxx_tools.audit.checks.tidy.run_command",
                        return_value=result):
            return run_tidy(cfg)

    def test_run_tidy_warning_output_fails_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(Path(tmp), _result(
                "src/a.cpp:1:1: warning: fake [check]"))
        self.assertFalse(result.ok)

    def test_run_tidy_warning_allowed_by_config_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(
                Path(tmp), _result("src/a.cpp:1:1: warning: fake [check]"),
                fail_on_warnings=False)
        self.assertTrue(result.ok)

    def test_run_tidy_error_output_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(
                Path(tmp), _result("src/a.cpp:1:1: error: fake [check]"),
                fail_on_warnings=False)
        self.assertFalse(result.ok)

    def test_run_tidy_nonzero_exit_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(Path(tmp), _result("", returncode=1))
        self.assertFalse(result.ok)

    def test_run_tidy_does_not_require_project_dot_clang_tidy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)

    def test_run_tidy_ignores_invalid_project_dot_clang_tidy(self):
        # cxx-audit 不读取项目 tidy 文件；即使它内容非法也不影响本次运行。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / ".clang-tidy", "not: [valid\n")
            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)

    def test_run_tidy_generates_config_from_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(
                cfg, tidy=dataclasses.replace(
                    cfg.tidy, groups={"null_pointer": True,
                                      "uninitialized": False,
                                      "common_bugs": False}))
            commands = []

            def fake_run(command, **kwargs):
                commands.append(list(command))
                return _result("")

            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            side_effect=fake_run):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)
        config_arg = next(arg for arg in commands[0]
                          if arg.startswith("--config="))
        payload = json.loads(config_arg[len("--config="):])
        self.assertEqual(payload["Checks"],
                         "-*,clang-analyzer-core.NullDereference")
        self.assertEqual(payload["SystemHeaders"], False)
        self.assertIn("src", payload["HeaderFilterRegex"])

    def test_run_tidy_with_no_enabled_groups_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(
                cfg, tidy=dataclasses.replace(
                    cfg.tidy, enabled=False,
                    groups={"common_bugs": False}))
            result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_empty_compile_db_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / "compile_commands.json", "[]\n")
            result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_report_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._run(root, _result("src/a.cpp:1:1: warning: fake [check]"))
            self.assertTrue((root / "reports" / "clang-tidy.txt").is_file())


    def test_run_tidy_build_error_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            with mock.patch("cxx_tools.audit.build.Builder.ensure_compile_commands",
                            side_effect=BuildError("boom")):
                result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_no_source_files_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            (root / "src" / "a.cpp").unlink()
            result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_unparsable_compile_db_returns_failure(self):
        # #2：坏数据库不再静默跳过过滤，而是给出带操作提示的失败。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / "compile_commands.json", "not json")
            result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("编译数据库校验失败", report)
        self.assertIn("make -n", report)

    def test_run_tidy_mojibake_compile_db_returns_actionable_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -Iæ¡\x8cé\x9d¢ -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json",
                       json.dumps(entry, ensure_ascii=False))
            result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("编码损坏", report)
        self.assertIn("非 ASCII", report)

    def test_run_tidy_skipped_files_are_counted_in_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / "src" / "b.cpp", "int b;\n")
            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
            self.assertTrue((root / "reports" / "clang-tidy.txt").is_file())
        self.assertTrue(result.ok)

    def test_run_tidy_mingw_args_are_prepared_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            cfg = _prepare(root)
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": ["g++", "-c", "-mthreads", "-include", "demo",
                              str(root / "src" / "a.cpp")],
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertTrue(result.ok)
        # Windows 上 MinGW 私有参数与 qmake PCH -include 都要剔除。
        self.assertEqual(prepared[0]["arguments"],
                         ["g++", "-c", str(root / "src" / "a.cpp")])

    def _run_with_arguments(self, root: Path, arguments: list[str],
                            fail_on_warnings: bool = False):
        """用自定义编译参数数据库运行 tidy（clang-tidy 用替身）。

        Args:
            root (Path): 测试工程根目录。
            arguments (list[str]): 插在编译器与 ``-c`` 之间的编译参数。
            fail_on_warnings (bool): 是否让 warning 诊断导致失败。

        Returns:
            CheckResult: tidy 结果。
        """
        cfg = _prepare(root, fail_on_warnings)
        source = root / "src" / "a.cpp"
        entry = [{
            "directory": str(root),
            "file": str(source),
            "arguments": ["c++"] + arguments + ["-c", str(source)],
        }]
        write_text(root / "compile_commands.json", json.dumps(entry))
        with mock.patch("cxx_tools.audit.checks.tidy.which",
                        return_value="/fake/clang-tidy"), \
             mock.patch("cxx_tools.audit.checks.tidy.run_command",
                        return_value=_result("")):
            return run_tidy(cfg)

    def test_run_tidy_strips_qmake_pch_include_on_posix(self):
        # qmake precompile_header 的 -include <TARGET> 在 POSIX 上也要剔除。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            result = self._run_with_arguments(root, ["-include", "demo"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertTrue(result.ok)
        self.assertNotIn("demo", prepared[0]["arguments"])
        self.assertNotIn("-include", prepared[0]["arguments"])
        self.assertIn("qmake PCH", report)

    def test_run_tidy_strips_gcc_only_args_on_posix(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            self._run_with_arguments(
                root, ["-mthreads", "-Wa,-mbig-obj", "-fno-keep-inline-dllexport"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertEqual(prepared[0]["arguments"],
                         ["c++", "-c", str(root / "src" / "a.cpp")])

    def test_run_tidy_strips_gch_include(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            self._run_with_arguments(root, ["-include", "prebuilt.pch"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertEqual(prepared[0]["arguments"],
                         ["c++", "-c", str(root / "src" / "a.cpp")])

    def test_run_tidy_strips_target_like_missing_include(self):
        # 不像头文件、又指向不存在文件的标识符值按 PCH 引用剔除。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            self._run_with_arguments(
                root, ["-include", "generated_pch_name"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertEqual(prepared[0]["arguments"],
                         ["c++", "-c", str(root / "src" / "a.cpp")])

    def test_run_tidy_keeps_real_include_file(self):
        # -include 指向真实存在的头文件时不能误删。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            write_text(root / "real.h", "// real header\n")
            result = self._run_with_arguments(root, ["-include", "real.h"])
            self.assertFalse((root / "clang-tidy-db").exists())
        self.assertTrue(result.ok)

    def test_run_tidy_keeps_missing_header_include(self):
        # 带 .h 后缀但文件暂不存在的 include 仍按真实头文件处理（保守）。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            result = self._run_with_arguments(root, ["-include", "later.h"])
            self.assertFalse((root / "clang-tidy-db").exists())
        self.assertTrue(result.ok)

    def test_run_tidy_strips_win32_gch_sibling_include(self):
        # win32-g++ 形态：-include release/pch.h，同级有 release/pch.h.gch。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            write_text(root / "release" / "pch.h", "#include <cstdio>\n")
            write_text(root / "release" / "pch.h.gch", "fake-gch")
            result = self._run_with_arguments(
                root, ["-include", "release/pch.h"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertTrue(result.ok)
        self.assertNotIn("-include", prepared[0]["arguments"])
        self.assertNotIn("release/pch.h", prepared[0]["arguments"])

    def test_run_tidy_strips_bare_pch_header_with_sibling_gch(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            write_text(root / "pch.h", "#include <cstdio>\n")
            write_text(root / "pch.h.gch", "fake-gch")
            self._run_with_arguments(root, ["-include", "pch.h"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertNotIn("-include", prepared[0]["arguments"])

    def test_run_tidy_strips_target_include_with_gch_directory(self):
        # POSIX qmake 形态：-include <TARGET> + 构建目录 <TARGET>.gch 目录；
        # 同名的已构建可执行文件不应让判定误以为它是真实头文件。
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            (root / "demo.gch").mkdir()
            write_text(root / "demo", "fake-binary")
            self._run_with_arguments(root, ["-include", "demo"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertNotIn("-include", prepared[0]["arguments"])

    def test_run_tidy_resolve_oserror_is_tolerated(self):
        import inspect
        import pathlib
        real_resolve = pathlib.Path.resolve
        state = {"raised": False}

        def fake_resolve(self, *args, **kwargs):
            # 只在 run_tidy 自身的过滤循环里模拟一次 OSError；sources/display_path
            # 里的 resolve 必须保持正常，否则测的就不是这条分支了。
            caller = inspect.stack()[1].function
            if (self.name == "a.cpp" and caller == "run_tidy"
                    and not state["raised"]):
                state["raised"] = True
                raise OSError("boom")
            return real_resolve(self, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            # 数据库只登记 b.cpp；a.cpp 在过滤时 resolve 失败应被容忍（跳过）。
            write_text(root / "src" / "b.cpp", "int b;\n")
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "b.cpp"),
                "command": "c++ -c src/b.cpp",
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            with mock.patch("pathlib.Path.resolve", fake_resolve), \
                 mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
        self.assertTrue(state["raised"])
        self.assertTrue(result.ok)

    def test_run_tidy_compile_db_notes_are_written_into_report(self):
        # Builder 的数据库校验/回退/新鲜度提示必须出现在报告与摘要里。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            fake_builder = mock.Mock()
            fake_builder.ensure_compile_commands.return_value = (
                root / "compile_commands.json")
            fake_builder.compile_db_notes = [
                "WARNING: 现有 compile_commands.json 已过期"]
            with mock.patch("cxx_tools.audit.checks.tidy.Builder",
                            return_value=fake_builder), \
                 mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertTrue(result.ok)
        self.assertIn("WARNING: 现有 compile_commands.json 已过期", report)
        self.assertIn("编译数据库 WARNING", result.summary)
        self.assertIn("WARNING:", result.details)


    def test_run_tidy_stale_compile_db_warns_in_report(self):
        # #8：显式数据库过期时输出显著 WARNING，但仍继续检查。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            database = root / "compile_commands.json"
            old = database.stat().st_mtime - 1000
            os.utime(database, (old, old))
            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertTrue(result.ok)
        self.assertIn("WARNING", report)
        self.assertIn("过期", report)
        self.assertIn("编译数据库 WARNING", result.summary)

    def test_resolve_clang_tidy_probes_candidates_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(cfg, tidy=dataclasses.replace(
                cfg.tidy, clang_tidy=["clang-tidy-17", "clang-tidy"]))
            calls = []

            def fake_which(name):
                """记录探测顺序，只让第二个候选可用。"""
                calls.append(name)
                return "/fake/clang-tidy" if name == "clang-tidy" else None

            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            side_effect=fake_which):
                resolved = resolve_clang_tidy(cfg)
        self.assertEqual(resolved, "/fake/clang-tidy")
        self.assertEqual(calls, ["clang-tidy-17", "clang-tidy"])

    def test_resolve_clang_tidy_all_missing_lists_checked_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(cfg, tidy=dataclasses.replace(
                cfg.tidy, clang_tidy=["clang-tidy-17", "clang-tidy"]))
            with mock.patch("cxx_tools.audit.checks.tidy.which", return_value=None):
                with self.assertRaises(ConfigError) as context:
                    resolve_clang_tidy(cfg)
        message = str(context.exception)
        self.assertIn("checked candidates: clang-tidy-17, clang-tidy", message)
        self.assertIn("clang-tidy-17", message)

    def test_run_tidy_all_candidates_missing_returns_actionable_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(cfg, tidy=dataclasses.replace(
                cfg.tidy, clang_tidy=["clang-tidy-17"]))
            with mock.patch("cxx_tools.audit.checks.tidy.which", return_value=None):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("clang-tidy-17", report)
        self.assertIn("checked candidates", report)

    def test_run_tidy_uses_first_available_candidate_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(cfg, tidy=dataclasses.replace(
                cfg.tidy, clang_tidy=["clang-tidy-17", "clang-tidy"]))
            commands = []

            def fake_which(name):
                """只让第二个候选可用。"""
                return "/fake/clang-tidy" if name == "clang-tidy" else None

            def fake_run(command, **kwargs):
                """记录 clang-tidy 调用。"""
                commands.append(list(command))
                return _result("")

            with mock.patch("cxx_tools.audit.checks.tidy.which",
                            side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.checks.tidy.run_command",
                            side_effect=fake_run):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)
        self.assertEqual(commands[0][0], "/fake/clang-tidy")

    def test_run_tidy_note_output_is_not_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(
                Path(tmp), _result("src/a.cpp:1:1: note: informational"),
                fail_on_warnings=True)
        self.assertTrue(result.ok)


class TestPchIncludeDetection(unittest.TestCase):
    """qmake / win32-g++ PCH ``-include`` 的保守判定。"""

    def test_value_with_gch_or_pch_suffix_is_pch(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertTrue(_is_pch_include("prebuilt.gch", "", directory))
            self.assertTrue(_is_pch_include("prebuilt.pch", "demo", directory))

    def test_win32_gch_sibling_marks_header_as_pch(self):
        # 实测评测形态：release/pch.h 是真实源文件，release/pch.h.gch 是 PCH。
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_text(directory / "release" / "pch.h", "#include <cstdio>\n")
            write_text(directory / "release" / "pch.h.gch", "fake-gch")
            self.assertTrue(_is_pch_include(
                "release/pch.h", "demo", directory))
            self.assertTrue(_is_pch_include(
                str(directory / "release" / "pch.h"), "demo", directory))

    def test_bare_pch_header_with_sibling_gch_is_pch(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_text(directory / "pch.h", "#include <cstdio>\n")
            write_text(directory / "pch.h.gch", "fake-gch")
            self.assertTrue(_is_pch_include("pch.h", "demo", directory))

    def test_posix_target_gch_directory_is_pch(self):
        # POSIX qmake：<TARGET>.gch 可能是目录；同名可执行文件不能让它被保留。
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "demo.gch").mkdir()
            write_text(directory / "demo", "fake-binary")
            self.assertTrue(_is_pch_include("demo", "demo", directory))

    def test_real_header_without_gch_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_text(directory / "extra.h", "// real header\n")
            self.assertFalse(_is_pch_include("extra.h", "demo", directory))

    def test_missing_normal_header_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(
                _is_pch_include("later.h", "demo", Path(tmp)))

    def test_missing_pch_like_name_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertTrue(
                _is_pch_include("precompiled.h", "", directory))
            self.assertTrue(_is_pch_include("stdafx.h", "demo", directory))

    def test_missing_bare_target_name_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertTrue(_is_pch_include("demo", "demo", directory))
            self.assertFalse(_is_pch_include("other", "demo", directory))
            # 未配置 target 时保留与 cxx_tools.ci 一致的宽松判定（裸名视为 PCH）。
            self.assertTrue(_is_pch_include("other", "", directory))


class TestFrameworkCompatAdvice(unittest.TestCase):
    """clang 版本与框架不兼容的定向建议判定。"""

    def _advice(self, output):
        """对单文件输出计算定向建议。"""
        return framework_compat_advice(
            [(Path("a.cpp"), _result(output))])

    def test_qt_header_parse_errors_trigger_advice(self):
        advice = self._advice(_framework_errors(4))
        self.assertIsNotNone(advice)
        self.assertIn("clang-tidy", advice)
        self.assertIn("clang-tidy-17", advice)
        self.assertIn("Qt 5.6", advice)

    def test_source_errors_do_not_trigger_advice(self):
        self.assertIsNone(self._advice(_source_errors(6)))

    def test_majority_source_errors_do_not_trigger_advice(self):
        output = _framework_errors(3) + "\n" + _source_errors(4)
        self.assertIsNone(self._advice(output))

    def test_non_parse_errors_in_framework_header_do_not_trigger(self):
        output = "\n".join(
            "/usr/include/c++/12/bits/stl_vector.h:{0}:5: error: "
            "static assertion failed: result type must be constructible"
            .format(10 + index) for index in range(4))
        self.assertIsNone(self._advice(output))

    def test_too_few_framework_errors_do_not_trigger(self):
        self.assertIsNone(self._advice(_framework_errors(1)))

    def test_two_framework_errors_trigger_advice(self):
        # 实测最小 Qt5.6 工程在 qflags.h 只报 2 条 error 也要给建议。
        advice = self._advice(_framework_errors(2))
        self.assertIsNotNone(advice)

    def test_qt56_qflags_redeclaration_errors_trigger_advice(self):
        # clang>=16 解析 Qt5.6 QFlags 的实际错误文本
        # （"multiple overloads ... instantiate to the same signature"）。
        output = "\n".join(
            "/opt/qt-5.6.3/include/QtCore/qflags.h:{0}:36: error: multiple "
            "overloads of 'operator&' instantiate to the same signature "
            "'QFlags<int> (int) const noexcept' [clang-diagnostic-error]"
            .format(122 + index) for index in range(2))
        self.assertIsNotNone(self._advice(output))

    def test_framework_warnings_only_do_not_trigger(self):
        output = "\n".join(
            "/opt/qt-5.6.3/include/QtCore/qflags.h:{0}:5: warning: "
            "invalid operands to binary expression".format(10 + index)
            for index in range(4))
        self.assertIsNone(self._advice(output))

    def test_msys2_and_msvc_paths_are_framework_headers(self):
        output = "\n".join((
            "/msys64/mingw64/include/qt6/QtCore/qflags.h:1:2: "
            "error: expected ')'",
            "C:\\Program Files\\Microsoft Visual Studio\\2022\\VC\\Tools\\"
            "MSVC\\14.40\\include\\xmemory:10:5: error: expected "
            "unqualified-id",
            "/opt/qt-5.6.3/include/QtCore/qobject.h:2:3: "
            "error: unknown type name 'QFlags'",
            "/usr/include/c++/12/bits/stl_algobase.h:4:5: "
            "error: no type named 'type'",
        ))
        self.assertIsNotNone(self._advice(output))

    def test_run_tidy_framework_errors_adds_version_advice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = TestTidy()._run(
                root, _result(_framework_errors(4)), fail_on_warnings=False)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("# 建议:", report)
        self.assertIn("clang-tidy-17", report)
        self.assertIn("疑似 clang 版本/框架不兼容", result.summary)

    def test_run_tidy_source_errors_do_not_add_version_advice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = TestTidy()._run(
                root, _result(_source_errors(6)), fail_on_warnings=False)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertNotIn("# 建议:", report)
        self.assertNotIn("疑似 clang 版本/框架不兼容", result.summary)



class TestCompileDbBom(unittest.TestCase):
    """tidy 读取编译数据库时容忍 UTF-8 BOM（bug-hunt task-18）。"""

    def test_compile_db_files_accepts_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src" / "a.cpp"
            write_text(source, "int a;\n")
            payload = json.dumps([{
                "directory": str(root),
                "file": str(source),
                "arguments": ["g++", "-c", str(source)],
            }])
            db = root / "compile_commands.json"
            db.write_bytes(b"\xef\xbb\xbf" + payload.encode("utf-8"))
            files = _compile_db_files(db)
        self.assertIsNotNone(files)
        self.assertIn(source.resolve(), files)

    def test_prepare_tidy_compile_db_accepts_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            payload = json.dumps([{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "g++ -mthreads -c src/a.cpp",
            }])
            db = root / "compile_commands.json"
            db.write_bytes(b"\xef\xbb\xbf" + payload.encode("utf-8"))
            prepared, _extra, _notes = _prepare_tidy_compile_db(db, [], cfg)
            data = json.loads(prepared.read_text(encoding="utf-8"))
        self.assertIn("-mthreads", payload)
        self.assertNotIn("-mthreads", data[0]["arguments"])

if __name__ == "__main__":
    unittest.main()


class TestFrameworkAdviceProjectRoot(unittest.TestCase):
    """项目内路径即使含 /qml/ 等框架特征也不能判成框架头。"""

    def _advice(self, output, root):
        return framework_compat_advice(
            [(Path("a.cpp"), _result(output))], root)

    def _local_qml_errors(self):
        return "\n".join(
            "C:\\proj\\src\\qml\\Generated{0}.cpp:{1}:5: error: expected ';'"
            .format(index, 10 + index) for index in range(3))

    def test_project_local_qml_errors_do_not_trigger_with_root(self):
        advice = self._advice(self._local_qml_errors(), Path("C:/proj"))
        self.assertIsNone(advice)

    def test_system_qt_errors_still_trigger_with_root(self):
        output = "\n".join(
            "C:\\Qt\\5.6.3\\include\\QtCore\\qflags.h:{0}:36: error: "
            "multiple overloads of 'operator&' instantiate to the same "
            "signature".format(120 + index) for index in range(3))
        advice = self._advice(output, Path("C:/proj"))
        self.assertIsNotNone(advice)

    def test_project_local_posix_qml_errors_do_not_trigger(self):
        # POSIX 设备上的真实诊断路径；root 也是 POSIX 风格。
        output = "\n".join(
            "/proj/src/qml/Generated{0}.cpp:{1}:5: error: expected ';'"
            .format(index, 10 + index) for index in range(3))
        self.assertIsNone(self._advice(output, Path("/proj")))

    def test_posix_system_qt_errors_still_trigger_with_root(self):
        output = "\n".join(
            "/opt/qt-5.6.3/include/QtCore/qflags.h:{0}:36: error: "
            "multiple overloads of 'operator&' instantiate to the same "
            "signature".format(120 + index) for index in range(3))
        self.assertIsNotNone(self._advice(output, Path("/proj")))


class TestMixedPathContainment(unittest.TestCase):
    """_is_inside_project 不依赖平台路径语义，POSIX/Windows 输入都正确。"""

    def test_windows_candidate_in_windows_root(self):
        cases = [
            (r"C:\proj\src\qml\Generated.cpp", Path("C:/proj")),
            ("C:/proj/src/a.cpp", Path(r"C:\proj")),
            (r"c:\proj\src\a.cpp", Path("C:/proj")),  # 盘符大小写
            (r"C:\proj/src/./qml/../qml/x.cpp", Path("C:/proj")),
            (r"C:\proj", Path("C:/proj")),
        ]
        for path, root in cases:
            self.assertTrue(_is_inside_project(path, root), (path, root))

    def test_posix_candidate_in_posix_root(self):
        for path in ("/proj/src/qml/Generated.cpp", "/proj/src/./a.cpp",
                     "/proj/src/../src/a.cpp", "/proj"):
            self.assertTrue(_is_inside_project(path, Path("/proj")), path)

    def test_system_and_other_drive_paths_are_outside(self):
        cases = [
            ("/usr/include/QtCore/qflags.h", Path("/proj")),
            (r"C:\msys64\ucrt64\include\QtCore\qflags.h", Path("C:/proj")),
            (r"C:\Qt\5.6.3\include\QtCore\qflags.h", Path("C:/proj")),
            (r"\\server\share\a.h", Path("C:/proj")),
            ("D:/proj/src/a.cpp", Path("C:/proj")),
            ("/usr/include/QtCore/qflags.h", Path("C:/proj")),
        ]
        for path, root in cases:
            self.assertFalse(_is_inside_project(path, root), (path, root))

    def test_posix_comparison_is_case_sensitive(self):
        self.assertFalse(_is_inside_project("/Proj/src/a.cpp", Path("/proj")))

    def test_relative_paths_resolve_against_project_root(self):
        self.assertTrue(_is_inside_project("src/a.cpp", Path("/proj")))
        self.assertTrue(_is_inside_project("src/../src/a.cpp", Path("/proj")))
        self.assertFalse(_is_inside_project("../outside/a.cpp", Path("/proj")))
        # 相对 root（"."）：相对路径视为项目内，".." 逃逸视为项目外。
        self.assertTrue(_is_inside_project("src/a.cpp", Path(".")))
        self.assertFalse(_is_inside_project("../a.cpp", Path(".")))


class TestPrepareCompileDb(unittest.TestCase):
    """command 形态的编译数据库清洗：参数边界不能丢。"""

    def test_command_form_is_rewritten_as_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            build = root / "build dir"
            write_text(build / "release" / "pch.h", "#include <cstdio>\n")
            write_text(build / "release" / "pch.h.gch", "fake-gch")
            db = root / "compile_commands.json"
            entry = [{
                "directory": str(build),
                "file": str(root / "src" / "a.cpp"),
                "command": ('g++ -I"inc dir" -include release/pch.h '
                            '-c "src a.cpp"'),
            }]
            db.write_text(json.dumps(entry), encoding="utf-8")
            prepared, _extra, _notes = _prepare_tidy_compile_db(
                db, [], cfg)
            data = json.loads(prepared.read_text(encoding="utf-8"))
            cleaned = data[0]
        self.assertNotIn("command", cleaned)
        self.assertIn("-Iinc dir", cleaned["arguments"])
        self.assertNotIn("-include", cleaned["arguments"])
        self.assertNotIn("release/pch.h", cleaned["arguments"])
