# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.tidy`` 的单元测试（run_command/which 全部用替身）。"""

import dataclasses
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


from cxx_tools.audit.checks.tidy import resolve_clang_tidy, run_tidy
from cxx_tools.common.compile_db.tidy import (framework_header_advice,
                                              is_inside_project)
# 私有函数直接测：数据库清洗的编排细节比只走 run_tidy 清晰。
from cxx_tools.audit.checks.tidy import (_ACTIVE_TIDY_PROCESSES,
                                          _cancel_running_tidy,
                                          _count_tidy_diagnostics,
                                          _generated_tidy_config,
                                          _limit_to_database,
                                          _prepare_tidy_compile_db,
                                          _project_include_dirs,
                                          _run_tidy_command, tidy_checks,
                                          tidy_header_filter)
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.errors import ConfigError
from cxx_tools.common.process import CommandResult
from tests.support.audit.project import (load_config_text, prepare_project,
                                         temp_dir, write_text)

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
compile_commands = "compile_commands.json"
fail_on_warnings = {fail_on_warnings}

[compat]
[cpd]
[asan]
[debug]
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


def _read_config_file_argument(command):
    """在假 clang-tidy 被调用的当下读取 ``--config-file`` 的 JSON。

    ``run_tidy`` 在 ``finally`` 里删除临时配置文件，所以配置内容必须在运行
    期（替身被调用时）读取，运行结束后只能断言文件已清理。

    Args:
        command (list[str]): 假 clang-tidy 的 argv。

    Returns:
        tuple[Path, dict]: 临时配置路径与解析后的配置。
    """
    argument = next(arg for arg in command
                    if arg.startswith("--config-file="))
    path = Path(argument[len("--config-file="):])
    return path, json.loads(path.read_text(encoding="utf-8"))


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
        with mock.patch("cxx_tools.common.tools.which",
                        return_value="/fake/clang-tidy"), \
             mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                        return_value=result):
            return run_tidy(cfg)

    def test_run_tidy_warning_output_fails_by_default(self):
        with temp_dir() as tmp:
            result = self._run(Path(tmp), _result(
                "src/a.cpp:1:1: warning: fake [check]"))
        self.assertFalse(result.ok)

    def test_run_tidy_warning_allowed_by_config_passes(self):
        with temp_dir() as tmp:
            result = self._run(
                Path(tmp), _result("src/a.cpp:1:1: warning: fake [check]"),
                fail_on_warnings=False)
        self.assertTrue(result.ok)

    def test_run_tidy_error_output_fails(self):
        with temp_dir() as tmp:
            result = self._run(
                Path(tmp), _result("src/a.cpp:1:1: error: fake [check]"),
                fail_on_warnings=False)
        self.assertFalse(result.ok)

    def test_run_tidy_nonzero_exit_fails(self):
        with temp_dir() as tmp:
            result = self._run(Path(tmp), _result("", returncode=1))
        self.assertFalse(result.ok)

    def test_run_tidy_does_not_require_project_dot_clang_tidy(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)

    def test_run_tidy_ignores_invalid_project_dot_clang_tidy(self):
        # cxx-audit 不读取项目 tidy 文件；即使它内容非法也不影响本次运行。
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / ".clang-tidy", "not: [valid\n")
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)

    def test_run_tidy_generates_config_from_groups(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(
                cfg, tidy=dataclasses.replace(
                    cfg.tidy, groups={"null_pointer": True,
                                      "uninitialized": False,
                                      "common_bugs": False}))
            captured = {}

            def fake_run(command, **kwargs):
                captured["path"], captured["config"] = (
                    _read_config_file_argument(command))
                return _result("")

            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            side_effect=fake_run):
                result = run_tidy(cfg)
            config_path = captured["path"]
        self.assertTrue(result.ok)
        payload = captured["config"]
        self.assertEqual(payload["Checks"],
                         "-*,clang-analyzer-core.NullDereference")
        self.assertEqual(payload["SystemHeaders"], False)
        self.assertIn("src", payload["HeaderFilterRegex"])
        # 运行结束必须清理临时配置文件（内联 --config 已改为 --config-file）。
        self.assertFalse(config_path.exists(), config_path)

    def test_run_tidy_passes_config_file_that_parses_during_run(self):
        # 回归：argv 用 --config-file，且该文件在运行期真实存在、是合法 JSON
        # （Windows .cmd 启动器无法传内联 --config=<JSON>，见 windows.md）。
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            captured = {}

            def fake_run(command, **kwargs):
                # 不能再出现内联 --config=<JSON>（Windows .cmd 下会被拆坏）。
                self.assertFalse(any(
                    arg.startswith("--config=") for arg in command))
                captured["path"], captured["config"] = (
                    _read_config_file_argument(command))
                self.assertTrue(captured["path"].is_file())
                return _result("")

            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            side_effect=fake_run):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)
        self.assertTrue(captured["config"]["SystemHeaders"] is False)
        self.assertIn("Checks", captured["config"])

    def test_run_tidy_removes_config_file_after_run(self):
        # 成功与失败（clang-tidy 非 0）两条路径都必须清理临时配置。
        for returncode in (0, 1):
            with temp_dir() as tmp:
                cfg = _prepare(Path(tmp))
                captured = {}

                def fake_run(command, **kwargs):
                    captured["path"], _config = _read_config_file_argument(
                        command)
                    return _result("", returncode=returncode)

                with mock.patch("cxx_tools.common.tools.which",
                                return_value="/fake/clang-tidy"), \
                     mock.patch(
                         "cxx_tools.audit.checks.tidy._run_tidy_command",
                         side_effect=fake_run):
                    result = run_tidy(cfg)
            self.assertEqual(result.ok, returncode == 0)
            self.assertFalse(
                captured["path"].exists(),
                "临时 --config-file 未清理：{0}".format(captured["path"]))

    def test_run_tidy_with_no_enabled_groups_returns_failure(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(
                cfg, tidy=dataclasses.replace(
                    cfg.tidy, groups={"common_bugs": False}))
            result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_empty_compile_db_returns_failure(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / "compile_commands.json", "[]\n")
            result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_report_is_written(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            self._run(root, _result("src/a.cpp:1:1: warning: fake [check]"))
            self.assertTrue((root / "reports" / "clang-tidy.txt").is_file())


    def test_run_tidy_build_error_returns_failure(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            with mock.patch("cxx_tools.audit.build.Builder.ensure_compile_commands",
                            side_effect=BuildError("boom")):
                result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_no_source_files_returns_failure(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            (root / "src" / "a.cpp").unlink()
            result = run_tidy(cfg)
        self.assertFalse(result.ok)

    def test_run_tidy_unparsable_compile_db_returns_failure(self):
        # #2：坏数据库不静默跳过过滤，而是给出带操作提示的失败。
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / "compile_commands.json", "not json")
            with mock.patch(
                    "cxx_tools.audit.checks.tidy.resolve_clang_tidy",
                    return_value=sys.executable):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("编译数据库校验失败", report)
        self.assertIn("make -n", report)

    def test_run_tidy_mojibake_compile_db_returns_actionable_failure(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -Iæ¡\x8cé\x9d¢ -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json",
                       json.dumps(entry, ensure_ascii=False))
            with mock.patch(
                    "cxx_tools.audit.checks.tidy.resolve_clang_tidy",
                    return_value=sys.executable):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("编码损坏", report)
        self.assertIn("非 ASCII", report)

    def test_run_tidy_skipped_files_are_counted_in_report(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            write_text(root / "src" / "b.cpp", "int b;\n")
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
            self.assertTrue((root / "reports" / "clang-tidy.txt").is_file())
        self.assertTrue(result.ok)

    def test_run_tidy_mingw_args_are_prepared_on_windows(self):
        with temp_dir() as tmp, mock.patch(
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
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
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
        with mock.patch("cxx_tools.common.tools.which",
                        return_value="/fake/clang-tidy"), \
             mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                        return_value=_result("")):
            return run_tidy(cfg)

    def test_run_tidy_strips_qmake_pch_include_on_posix(self):
        # qmake precompile_header 的 -include <TARGET> 在 POSIX 上也要剔除。
        with temp_dir() as tmp, mock.patch(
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
        with temp_dir() as tmp, mock.patch(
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
        with temp_dir() as tmp, mock.patch(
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
        with temp_dir() as tmp, mock.patch(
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
        with temp_dir() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            write_text(root / "real.h", "// real header\n")
            result = self._run_with_arguments(root, ["-include", "real.h"])
            self.assertFalse((root / "clang-tidy-db").exists())
        self.assertTrue(result.ok)

    def test_run_tidy_keeps_missing_header_include(self):
        # 带 .h 后缀但文件暂不存在的 include 仍按真实头文件处理（保守）。
        with temp_dir() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            result = self._run_with_arguments(root, ["-include", "later.h"])
            self.assertFalse((root / "clang-tidy-db").exists())
        self.assertTrue(result.ok)

    def test_run_tidy_strips_win32_gch_sibling_include(self):
        # win32-g++ 形态：-include release/pch.h，同级有 release/pch.h.gch。
        with temp_dir() as tmp, mock.patch(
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
        with temp_dir() as tmp, mock.patch(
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
        with temp_dir() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            (root / "demo.gch").mkdir()
            write_text(root / "demo", "fake-binary")
            self._run_with_arguments(root, ["-include", "demo"])
            prepared = json.loads(
                (root / "clang-tidy-db" / "compile_commands.json").read_text(
                    encoding="utf-8"))
        self.assertNotIn("-include", prepared[0]["arguments"])

    def test_limit_to_database_tolerates_resolve_oserror(self):
        import pathlib
        real_resolve = pathlib.Path.resolve

        def fake_resolve(self, *args, **kwargs):
            if self.name == "a.cpp":
                raise OSError("boom")
            return real_resolve(self, *args, **kwargs)

        with temp_dir() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            a_cpp = root / "src" / "a.cpp"
            b_cpp = root / "src" / "b.cpp"
            a_cpp.write_text("int a;\n", encoding="utf-8")
            b_cpp.write_text("int b;\n", encoding="utf-8")
            entry = [{
                "directory": str(root),
                "file": str(b_cpp),
                "command": "c++ -c src/b.cpp",
            }]
            database = root / "compile_commands.json"
            database.write_text(json.dumps(entry), encoding="utf-8")
            with mock.patch("pathlib.Path.resolve", fake_resolve):
                selected, skipped = _limit_to_database(
                    [a_cpp, b_cpp], database)
        self.assertEqual(selected, [b_cpp])
        self.assertEqual(skipped, 1)

    def test_run_tidy_compile_db_notes_are_written_into_report(self):
        # Builder 的数据库校验/回退/新鲜度提示必须出现在报告与摘要里。
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            fake_builder = mock.Mock()
            fake_builder.ensure_compile_commands.return_value = (
                root / "compile_commands.json")
            fake_builder.compile_db_notes = [
                "WARNING: 现有 compile_commands.json 已过期"]
            with mock.patch("cxx_tools.audit.checks.tidy.Builder",
                            return_value=fake_builder), \
                 mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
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
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            database = root / "compile_commands.json"
            old = database.stat().st_mtime - 1000
            os.utime(database, (old, old))
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            return_value=_result("")):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertTrue(result.ok)
        self.assertIn("WARNING", report)
        self.assertIn("过期", report)
        self.assertIn("编译数据库 WARNING", result.summary)

    def test_resolve_clang_tidy_probes_candidates_in_order(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(cfg, tidy=dataclasses.replace(
                cfg.tidy, clang_tidy=["clang-tidy-17", "clang-tidy"]))
            calls = []

            def fake_which(name):
                """记录探测顺序，只让第二个候选可用。"""
                calls.append(name)
                return "/fake/clang-tidy" if name == "clang-tidy" else None

            with mock.patch("cxx_tools.common.tools.which",
                            side_effect=fake_which):
                resolved = resolve_clang_tidy(cfg)
        self.assertEqual(resolved, "/fake/clang-tidy")
        self.assertEqual(calls, ["clang-tidy-17", "clang-tidy"])

    def test_resolve_clang_tidy_all_missing_lists_checked_candidates(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(cfg, tidy=dataclasses.replace(
                cfg.tidy, clang_tidy=["clang-tidy-17", "clang-tidy"]))
            with mock.patch("cxx_tools.common.tools.which", return_value=None):
                with self.assertRaises(ConfigError) as context:
                    resolve_clang_tidy(cfg)
        message = str(context.exception)
        self.assertIn("checked candidates: clang-tidy-17, clang-tidy", message)
        self.assertIn("clang-tidy-17", message)

    def test_run_tidy_all_candidates_missing_returns_actionable_failure(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            cfg = dataclasses.replace(cfg, tidy=dataclasses.replace(
                cfg.tidy, clang_tidy=["clang-tidy-17"]))
            with mock.patch("cxx_tools.common.tools.which", return_value=None):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("clang-tidy-17", report)
        self.assertIn("checked candidates", report)

    def test_run_tidy_uses_first_available_candidate_path(self):
        with temp_dir() as tmp:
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

            with mock.patch("cxx_tools.common.tools.which",
                            side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            side_effect=fake_run):
                result = run_tidy(cfg)
        self.assertTrue(result.ok)
        self.assertEqual(commands[0][0], "/fake/clang-tidy")

    def test_run_tidy_note_output_is_not_counted(self):
        with temp_dir() as tmp:
            result = self._run(
                Path(tmp), _result("src/a.cpp:1:1: note: informational"),
                fail_on_warnings=True)
        self.assertTrue(result.ok)


class TestFrameworkCompatAdvice(unittest.TestCase):
    """clang 版本与框架不兼容的定向建议判定。"""

    root = Path("/tmp/cxx-audit-project")

    def _advice(self, output):
        """对单文件输出计算定向建议。"""
        return framework_header_advice(
            [_result(output).output or ""], self.root)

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
        with temp_dir() as tmp:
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
        with temp_dir() as tmp:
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

    def test_prepare_tidy_compile_db_accepts_bom(self):
        with temp_dir() as tmp:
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


class TestFrameworkAdviceProjectRoot(unittest.TestCase):
    """项目内路径即使含 /qml/ 等框架特征也不能判成框架头。"""

    def _advice(self, output, root):
        return framework_header_advice([output], root)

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
    """is_inside_project 不依赖平台路径语义，POSIX/Windows 输入都正确。"""

    def test_windows_candidate_in_windows_root(self):
        cases = [
            (r"C:\proj\src\qml\Generated.cpp", Path("C:/proj")),
            ("C:/proj/src/a.cpp", Path(r"C:\proj")),
            (r"c:\proj\src\a.cpp", Path("C:/proj")),  # 盘符大小写
            (r"C:\proj/src/./qml/../qml/x.cpp", Path("C:/proj")),
            (r"C:\proj", Path("C:/proj")),
        ]
        for path, root in cases:
            self.assertTrue(is_inside_project(path, root), (path, root))

    def test_posix_candidate_in_posix_root(self):
        for path in ("/proj/src/qml/Generated.cpp", "/proj/src/./a.cpp",
                     "/proj/src/../src/a.cpp", "/proj"):
            self.assertTrue(is_inside_project(path, Path("/proj")), path)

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
            self.assertFalse(is_inside_project(path, root), (path, root))

    def test_posix_comparison_is_case_sensitive(self):
        self.assertFalse(is_inside_project("/Proj/src/a.cpp", Path("/proj")))

    def test_relative_paths_resolve_against_project_root(self):
        self.assertTrue(is_inside_project("src/a.cpp", Path("/proj")))
        self.assertTrue(is_inside_project("src/../src/a.cpp", Path("/proj")))
        self.assertFalse(is_inside_project("../outside/a.cpp", Path("/proj")))
        # 相对 root（"."）：相对路径视为项目内，".." 逃逸视为项目外。
        self.assertTrue(is_inside_project("src/a.cpp", Path(".")))
        self.assertFalse(is_inside_project("../a.cpp", Path(".")))


class TestPrepareCompileDb(unittest.TestCase):
    """command 形态的编译数据库清洗：参数边界不能丢。"""

    def test_command_form_is_rewritten_as_arguments(self):
        with temp_dir() as tmp:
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


class TestHeaderFilter(unittest.TestCase):
    """HeaderFilterRegex 同时匹配相对路径与项目根绝对路径（bug-hunt P1-1）。"""

    def test_relative_source_paths_match(self):
        regex = tidy_header_filter(["src", "include"], Path("/tmp/proj"))
        self.assertTrue(re.search(regex, "src/a.h"))
        self.assertTrue(re.search(regex, "./src/a.h"))
        self.assertTrue(re.search(regex, r"src\a.h"))
        self.assertTrue(re.search(regex, "include/sub/b.hpp"))
        self.assertTrue(re.search(regex, r"include\sub\b.hpp"))

    def test_absolute_path_under_project_root_matches(self):
        # CMake 生成的 -I 通常是绝对路径，clang-tidy 对头文件的诊断也打印
        # 绝对路径；只匹配相对路径时这些诊断会被静默丢弃。
        regex = tidy_header_filter(["src"], Path("/tmp/proj"))
        self.assertTrue(re.search(regex, "/tmp/proj/src/b.h"))
        self.assertTrue(re.search(
            regex, "/tmp/proj/src/nested/deep/b.h"))

    def test_windows_path_separators_match(self):
        # Windows 上 str(Path) 是反斜杠，而 clang 诊断路径可能混用 / 与 \；
        # 生成的正则必须两种分隔符都接受（POSIX 上也要能跑同一份实现）。
        root = Path(r"C:\proj")
        regex = tidy_header_filter(["src"], root)
        for candidate in (r"C:\proj\src\b.h",
                          "C:/proj/src/b.h",
                          r"C:\proj/src\b.h"):
            self.assertTrue(re.search(regex, candidate), candidate)
        self.assertIsNone(re.search(regex, r"C:\other\src\b.h"))
        self.assertIsNone(re.search(regex, "D:/proj/src/b.h"))

    def test_framework_and_system_headers_do_not_match(self):
        regex = tidy_header_filter(["src", "include"], Path("/tmp/proj"))
        self.assertIsNone(re.search(regex, "/usr/include/c++/12/bits/x.h"))
        self.assertIsNone(re.search(
            regex, "/opt/qt-5.6.3/include/QtCore/qflags.h"))
        self.assertIsNone(re.search(regex, "/other/project/src/b.h"))

    def test_root_none_keeps_relative_only_behavior(self):
        regex = tidy_header_filter(["src"])
        self.assertTrue(re.search(regex, "src/a.h"))
        self.assertIsNone(re.search(regex, "/tmp/proj/src/a.h"))

    def test_dot_source_dir_falls_back_to_any(self):
        self.assertEqual(tidy_header_filter(["."], Path("/tmp/proj")), ".*")

    def test_generated_regex_is_posix_ere_compatible(self):
        # clang-tidy 用 llvm::Regex（POSIX ERE）匹配 HeaderFilterRegex，
        # 不支持 (?:...) 非捕获组；混进去会让整条正则失配。
        regex = tidy_header_filter(["src", "include"], Path("/tmp/proj"))
        self.assertNotIn("(?:", regex)

    def test_generated_config_uses_root_absolute_path(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            captured = {}

            def fake_run(command, **kwargs):
                _path, captured["config"] = _read_config_file_argument(
                    command)
                return _result("")

            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            side_effect=fake_run):
                run_tidy(cfg)
            payload = captured["config"]
        absolute = str(root / "src" / "a.h")
        regex = payload["HeaderFilterRegex"]
        # Windows 的 str(Path) 用反斜杠；POSIX 用正斜杠。两种都要匹配。
        for candidate in (absolute, absolute.replace("\\", "/")):
            self.assertTrue(re.search(regex, candidate), candidate)


class TestHeaderFilterIncludeDirs(unittest.TestCase):
    """HeaderFilterRegex 覆盖 include/ 与项目内 -I 头文件目录（bug-hunt A-1）。"""

    def test_convention_include_dirs_are_added_when_present(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "include").mkdir()
            (root / "inc").mkdir()
            regex = tidy_header_filter(["src"], root)
            for candidate in (str(root / "include" / "x.h"),
                              "include/x.h",
                              str(root / "inc" / "x.h")):
                self.assertTrue(re.search(regex, candidate), candidate)
            self.assertIsNone(re.search(regex, str(root / "third" / "x.h")))
            self.assertIsNone(re.search(regex, "/usr/include/x.h"))

    def test_convention_absent_does_not_widen_filter(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            regex = tidy_header_filter(["src"], root)
        # 没有 include/ 目录时不凭空放开（避免把第三方头文件带进来）。
        self.assertIsNone(re.search(regex, "include/x.h"))

    def test_explicit_include_dirs_parameter_is_used(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            regex = tidy_header_filter(["src"], root, ["headers/generated"])
        self.assertTrue(re.search(regex, str(root / "headers" / "generated" / "g.h")))
        self.assertTrue(re.search(regex, "headers/generated/g.h"))

    def test_project_include_dirs_filters_third_party_and_build_dirs(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            write_text(root / "src" / "a.cpp", "int x;\n")
            (root / "include").mkdir()
            (root / "build" / "gen").mkdir(parents=True)
            (root / "thirdparty" / "lib").mkdir(parents=True)
            outside = root.parent / "missing-outside-header-dir-xyz"
            db = root / "compile_commands.json"
            db.write_text(json.dumps([{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": [
                    "c++", "-Iinclude",
                    "-isystem", str(root / "thirdparty" / "lib"),
                    "-I", str(root / "build" / "gen"),
                    "-I", str(outside),
                    "-Igone",
                    "-c", "src/a.cpp",
                ],
            }], ensure_ascii=False), encoding="utf-8")
            dirs = _project_include_dirs(
                db, root, (root / "build",))
        # 只保留项目根内、真实存在、非构建目录的 -I；-isystem 一律不收纳。
        self.assertEqual(dirs, ["include"])

    def test_root_vendored_plain_include_dir_is_included(self):
        # 文档口径（bug-hunt NA-6）：项目根内 vendored 头用普通 -I 引入时
        # 无法与项目自有头目录区分，会被纳入 HeaderFilter（可能产生告警）；
        # 用 -isystem 引入则不纳入。该用例把文档承诺的行为钉住。
        with temp_dir() as tmp:
            root = Path(tmp)
            write_text(root / "src" / "a.cpp", "int x;\n")
            write_text(root / "third_party" / "vendor.h",
                       "int vendored;\n")
            db = root / "compile_commands.json"
            db.write_text(json.dumps([{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": ["c++", "-Ithird_party", "-c", "src/a.cpp"],
            }], ensure_ascii=False), encoding="utf-8")
            dirs = _project_include_dirs(db, root)
            regex = tidy_header_filter(["src"], root, dirs)
            self.assertEqual(dirs, ["third_party"])
            self.assertTrue(re.search(
                regex, str(root / "third_party" / "vendor.h")))
            # -isystem 引入同一目录：不纳入过滤，vendored 头告警被排除。
            db.write_text(json.dumps([{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": ["c++", "-isystem", "third_party",
                              "-c", "src/a.cpp"],
            }], ensure_ascii=False), encoding="utf-8")
            self.assertEqual(_project_include_dirs(db, root), [])
            self.assertIsNone(re.search(
                tidy_header_filter(["src"], root), 
                str(root / "third_party" / "vendor.h")))

    def test_generated_config_includes_database_include_dirs(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            prepare_project(root)
            (root / "include").mkdir()
            (root / "include" / "api.h").write_text("", encoding="utf-8")
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": ["c++", "-Iinclude", "-c", "src/a.cpp"],
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            cfg = load_config_text(
                root, BASE.format(fail_on_warnings="true"))
            captured = {}

            def fake_run(command, **kwargs):
                _path, captured["config"] = _read_config_file_argument(
                    command)
                return _result("")

            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            side_effect=fake_run):
                run_tidy(cfg)
            payload = captured["config"]
        regex = payload["HeaderFilterRegex"]
        header = str(root / "include" / "api.h")
        self.assertTrue(re.search(regex, header), regex)

    def test_generated_config_without_db_keeps_sources_only(self):
        # 不传数据库（如 --dry-run 路径）时不能悄悄扩大过滤范围。
        with temp_dir() as tmp:
            root = Path(tmp)
            prepare_project(root)
            (root / "include").mkdir()
            cfg = load_config_text(
                root, BASE.format(fail_on_warnings="true"))
            config, _text = _generated_tidy_config(cfg)
        self.assertIn("include", config["HeaderFilterRegex"])

    def test_include_dir_with_nul_byte_is_skipped_without_crash(self):
        # 损坏的编译数据库条目可能带 NUL：Path.resolve() 抛 ValueError，
        # 旧实现让 traceback 穿透 run_tidy。修复后按"不存在"跳过
        # （bug-hunt 2026-12-15）。
        with temp_dir() as tmp:
            root = Path(tmp)
            write_text(root / "src" / "a.cpp", "int x;\n")
            db = root / "compile_commands.json"
            db.write_text(json.dumps([{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "arguments": ["c++", "-I", "bad\u0000dir",
                              "-c", "src/a.cpp"],
            }]), encoding="utf-8")
            dirs = _project_include_dirs(db, root)
        self.assertEqual(dirs, [])


class TestHeaderFilterSourceNormalization(unittest.TestCase):
    """等价路径写法生成同一份 HeaderFilterRegex（bug-hunt 2026-12-15）。

    旧实现逐字拼源码目录：``sources = ["./src"]``、``["src/."]`` 生成的
    正则只匹配 ``./src/...``，clang-tidy 打印的 ``src/foo.h`` 诊断会被静默
    丢弃（与 HeaderFilterRegex 的设计目的相反）。
    """

    root = Path("/tmp/proj")

    def test_equivalent_relative_source_spellings_generate_same_filter(self):
        baseline = tidy_header_filter(["src"], self.root)
        for sources in (["./src"], ["src/"], ["src/."], ["src/./"]):
            self.assertEqual(tidy_header_filter(sources, self.root), baseline,
                             sources)
        for candidate in ("src/a.h", "./src/a.h", "/tmp/proj/src/a.h"):
            self.assertTrue(re.search(baseline, candidate), candidate)

    def test_nested_source_dir_is_normalized(self):
        regex = tidy_header_filter(["src/gen"], self.root)
        self.assertTrue(re.search(regex, "src/gen/a.h"))
        self.assertTrue(re.search(regex, "/tmp/proj/src/gen/a.h"))

    def test_absolute_source_dir_matches_absolute_diagnostic(self):
        # 项目根之外的共享源码树：clang-tidy 打印绝对路径，必须能匹配。
        regex = tidy_header_filter(["/shared/src"], self.root)
        self.assertTrue(re.search(regex, "/shared/src/a.h"))
        self.assertIsNone(re.search(regex, "src/a.h"))


class TestTidyCommandTimeout(unittest.TestCase):
    """tidy 外部命令受 [project].timeout_sec 约束（bug-hunt A-5）。"""

    def test_run_tidy_command_timeout_returns_124(self):
        started = time.monotonic()
        result = _run_tidy_command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=Path(tempfile.gettempdir()), timeout=1)
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 124)
        self.assertIn("[timeout]", result.stderr)
        self.assertLess(elapsed, 20)

    def test_run_tidy_passes_configured_timeout(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            prepare_project(root)
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            cfg = load_config_text(
                root,
                BASE.format(fail_on_warnings="true").replace(
                    'build_system = "cmake"',
                    'build_system = "cmake"\ntimeout_sec = 7'))
            calls = []

            def fake_run(command, **kwargs):
                calls.append(kwargs.get("timeout"))
                return _result("")

            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.checks.tidy._run_tidy_command",
                            side_effect=fake_run):
                run_tidy(cfg)
        self.assertEqual(calls, [7])


class TestDiagnosticCounting(unittest.TestCase):
    """只统计诊断头行，不把源码上下文行当诊断（bug-hunt P1-2）。"""

    def _count(self, output):
        return _count_tidy_diagnostics(
            [(Path("a.cpp"), _result(output))])

    def test_diagnostic_header_lines_are_counted(self):
        errors, warnings, failed = self._count(
            "src/a.cpp:1:5: error: bad [check]\n"
            "src/a.cpp:2:5: warning: meh [check]\n")
        self.assertEqual((errors, warnings, failed), (1, 1, 0))

    def test_source_context_lines_are_not_counted(self):
        # clang-tidy 默认打印源码上下文行；行里出现 error:/warning: 字样
        # （注释、字符串）不能被当成新的诊断。
        output = (
            "src/a.cpp:3:5: warning: identical branches [bugprone-branch-clone]\n"
            "    3 |     return x;  // error: identical branches\n"
            "      |     ^~~~~~~~~\n"
            "src/a.cpp:9:5: warning: fake [check]\n"
            "    9 |     const char* s = \"warning: text\";\n"
            "      |     ^~~~~~~~~~~~~~\n")
        errors, warnings, _failed = self._count(output)
        self.assertEqual(errors, 0)
        self.assertEqual(warnings, 2)

    def test_note_lines_are_not_counted(self):
        errors, warnings, _failed = self._count(
            "src/a.cpp:1:1: note: informational\n"
            "src/a.cpp:1:1: warning: real [check]\n")
        self.assertEqual(errors, 0)
        self.assertEqual(warnings, 1)

    def test_fail_on_warnings_false_passes_with_context_error_text(self):
        # 复现：告警所在行的上下文里含 "// error:"，旧实现计为 error
        # → fail_on_warnings=false 也 FAIL。
        output = (
            "src/a.cpp:3:5: warning: identical branches "
            "[bugprone-branch-clone]\n"
            "    3 |     if (x) return 1;  // error: identical branches\n"
            "      |     ^~~~~~~~~\n")
        with temp_dir() as tmp:
            result = TestTidy()._run(Path(tmp), _result(output),
                                     fail_on_warnings=False)
        self.assertTrue(result.ok)
        self.assertIn("0 个错误，1 个警告", result.summary)

    def test_context_line_error_still_fails_fail_on_warnings_true(self):
        output = (
            "src/a.cpp:3:5: warning: identical branches "
            "[bugprone-branch-clone]\n"
            "    3 |     if (x) return 1;  // error: identical branches\n"
            "      |     ^~~~~~~~~\n")
        with temp_dir() as tmp:
            result = TestTidy()._run(Path(tmp), _result(output))
        self.assertFalse(result.ok)


class TestCompilerWarningsGroup(unittest.TestCase):
    """compiler_warnings 组在 clang-tidy 21/22 上可用（bug-hunt P2-3）。"""

    def test_only_group_gets_sentinel_check_for_nonempty_registry(self):
        checks = tidy_checks({"compiler_warnings": True})
        self.assertEqual(checks[0], "-*")
        self.assertIn("clang-diagnostic-*", checks)
        # clang-tidy 21/22 的 clang-diagnostic-* 不匹配注册检查项，单独打开
        # 该组时需要一个真实检查项让 clang-tidy 进入正常流程。
        self.assertGreater(len([c for c in checks
                                if c not in ("-*", "clang-diagnostic-*")]), 0)

    def test_combined_groups_use_regular_checks(self):
        checks = tidy_checks({"common_bugs": True,
                              "compiler_warnings": True})
        self.assertIn("bugprone-*", checks)
        self.assertIn("clang-diagnostic-*", checks)
        self.assertNotIn("readability-identifier-naming", checks)

    def test_run_tidy_reports_actionable_error_on_no_checks_enabled(self):
        # 兜底：即使某个工具版本仍拒绝检查集，也不能把 usage 转储当诊断写进
        # 报告，而是给出可操作错误。
        with temp_dir() as tmp:
            root = Path(tmp)
            cfg = _prepare(root)
            usage = ("USAGE: clang-tidy [options] <source0> [... <sourceN>]\n"
                     "Error: no checks enabled.\n")
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch(
                     "cxx_tools.audit.checks.tidy._run_tidy_command",
                     return_value=_result(usage, returncode=1)):
                result = run_tidy(cfg)
            report = (root / "reports" / "clang-tidy.txt").read_text(
                encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("no checks enabled", report)
        self.assertIn("clang-tidy 21+", report)
        self.assertNotIn("USAGE: clang-tidy", report)


@unittest.skipIf(os.name == "nt",
                 "Windows 控制台中断语义不同，取消由进程树清理兜底")
class TestTidyInterruptCancellation(unittest.TestCase):
    """Ctrl-C 时取消正在跑的 clang-tidy 进程（bug-hunt P2-5）。"""

    def test_cancel_running_tidy_processes_ends_worker_quickly(self):
        event = threading.Event()
        result_box = {}

        def worker():
            result_box["result"] = _run_tidy_command(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=Path(tempfile.gettempdir()), cancel_event=event)

        thread = threading.Thread(target=worker)
        thread.start()
        deadline = time.monotonic() + 10
        while not _ACTIVE_TIDY_PROCESSES and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(_ACTIVE_TIDY_PROCESSES, "子进程未启动")
        started = time.monotonic()
        _cancel_running_tidy(event)
        thread.join(timeout=10)
        elapsed = time.monotonic() - started
        self.assertFalse(thread.is_alive(), "取消后 worker 仍被慢命令阻塞")
        self.assertLess(elapsed, 5)
        self.assertNotEqual(result_box["result"].returncode, 0)

    def test_cancelled_event_skips_new_process(self):
        event = threading.Event()
        event.set()
        started = time.monotonic()
        result = _run_tidy_command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=Path(tempfile.gettempdir()), cancel_event=event)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(result.returncode, 130)


if __name__ == "__main__":
    unittest.main()
