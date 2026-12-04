# -*- coding: utf-8 -*-
"""standardize/tidy_fixit 的单元测试。"""

from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest import mock


from cxx_tools.common.process import CommandResult
from cxx_tools.standardize import tidy_fixit
from cxx_tools.common.compile_db.tidy import framework_header_advice
from cxx_tools.standardize.errors import StandardizeError
from tests.support.ci.fakes import FakeTool


class TestTidyFixit(unittest.TestCase):
    """clang-tidy 导出 fix，再由官方 clang-apply-replacements 合并落盘。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        (self.root / "third_party").mkdir()
        self.source = self.root / "src" / "main.cpp"
        self.source.write_text("int x = 0;\n", encoding="utf-8")
        self.other = self.root / "third_party" / "vendor.h"
        self.other.write_text("inline int vendor() { return 2; }\n",
                              encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _replacement(self, file_path, offset, length, text):
        return (
            "        - FilePath:        '{0}'\n"
            "          Offset:          {1}\n"
            "          Length:          {2}\n"
            "          ReplacementText: '{3}'\n").format(
                file_path, offset, length, text)

    def _fixes(self, *replacements):
        """构造 clang-tidy --export-fixes 风格的单诊断 YAML。"""
        body = "".join(replacements) or self._replacement(
            "src/main.cpp", 8, 1, "42")
        return (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  test\n"
            "    DiagnosticMessage:\n"
            "      Message:         test\n"
            "      FilePath:        'src/main.cpp'\n"
            "      FileOffset:      8\n"
            "      Replacements:\n"
            "{1}"
            "    Level:           Warning\n"
            "    BuildDirectory:  '{0}'\n"
            "...\n").format(self.root, body)

    def _cfg(self, tidy, **extra):
        cfg = {"root": str(self.root), "clang_tidy_path": tidy.path,
               "clang_tidy_candidates": [tidy.path],
               "tidy_extra_args": []}
        cfg.update(extra)
        return cfg

    def _apply_calls(self, tool):
        calls = Path(tool.apply_tool.calls_path)
        if not calls.is_file():
            return []
        return [json.loads(line) for line in
                calls.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_tidy_file_applies_current_file_fix(self):
        tool = FakeTool.clang_tidy(str(self.root), self._fixes())
        result = tidy_fixit.tidy_file(
            self._cfg(tool), str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 42;\n")
        # 源文件在 --apply 之前保持原样。
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int x = 0;\n")

    def test_tidy_file_exports_fixes_for_the_apply_directory(self):
        tool = FakeTool.clang_tidy(str(self.root), self._fixes())
        tidy_fixit.tidy_file(self._cfg(tool), str(self.source), None)
        arguments = json.loads(
            Path(tool.calls_path).read_text(encoding="utf-8").splitlines()[-1])
        export = [item for item in arguments
                  if item.startswith("--export-fixes=")]
        self.assertEqual(len(export), 1)
        export_path = export[0].split("=", 1)[1]
        # clang-tidy 只接受文件形式的 --export-fixes；文件放在之后交给
        # clang-apply-replacements 的 fixes 目录里。
        self.assertEqual(os.path.basename(export_path), "fixes.yaml")
        self.assertEqual(os.path.basename(os.path.dirname(export_path)),
                         "export")

    def test_exported_fixes_are_handed_to_apply_replacements(self):
        tool = FakeTool.clang_tidy(str(self.root), self._fixes())
        result = tidy_fixit.tidy_file(
            self._cfg(tool), str(self.source), None)
        calls = self._apply_calls(tool)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0]), 1)
        self.assertEqual(os.path.basename(calls[0][0]), "fixes")
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 42;\n")

    def test_fix_for_another_file_is_not_applied(self):
        """被 include 的其它文件不在暂存结果里，官方工具也不能写它。"""
        tool = FakeTool.clang_tidy(
            str(self.root),
            self._fixes(
                self._replacement("src/main.cpp", 8, 1, "42"),
                self._replacement("third_party/vendor.h", 22, 1, "9")))
        result = tidy_fixit.tidy_file(
            self._cfg(tool), str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 42;\n")
        self.assertEqual(self.other.read_text(encoding="utf-8"),
                         "inline int vendor() { return 2; }\n")

    def test_apply_directory_only_references_staged_copy(self):
        """交给合并工具的所有路径都指向临时副本，不指向真实源码。"""
        tool = FakeTool.clang_tidy(
            str(self.root),
            self._fixes(
                self._replacement("src/main.cpp", 8, 1, "42"),
                self._replacement("third_party/vendor.h", 22, 1, "9")))
        seen = {}
        real_run_command = tidy_fixit.run_command

        def run_command(command, cwd=None, **kwargs):
            if "clang-apply-replacements" in os.path.basename(command[0]):
                directory = command[1]
                seen["yaml"] = "".join(
                    Path(directory, name).read_text(encoding="utf-8")
                    for name in sorted(os.listdir(directory)))
                seen["staged"] = Path(directory, "..", "files", "main.cpp")
                seen["staged_text"] = seen["staged"].read_text(
                    encoding="utf-8")
                return CommandResult(list(command), 0, "", "", 0.0)
            return real_run_command(command, cwd, **kwargs)

        with mock.patch.object(tidy_fixit, "run_command", side_effect=run_command):
            tidy_fixit.tidy_file(self._cfg(tool), str(self.source), None)
        self.assertIn(os.path.join("files", "main.cpp"), seen["yaml"])
        self.assertNotIn(str(self.source), seen["yaml"])
        self.assertNotIn(str(self.other), seen["yaml"])
        self.assertEqual(seen["staged_text"], "int x = 0;\n")

    def test_tidy_file_without_fixes_returns_original(self):
        tool = FakeTool.clang_tidy(str(self.root), "")
        result = tidy_fixit.tidy_file(
            self._cfg(tool), str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 0;\n")
        # 没有导出 fix 时不需要合并工具；这里若被调用会多出一条记录。
        self.assertEqual(self._apply_calls(tool), [])

    def test_tidy_file_missing_apply_tool_raises(self):
        tool = FakeTool.clang_tidy(str(self.root), self._fixes())
        with mock.patch(
                "cxx_tools.common.tools.which",
                return_value=None):
            with self.assertRaises(StandardizeError) as caught:
                tidy_fixit.tidy_file(
                    self._cfg(tool), str(self.source), None)
        self.assertIn("clang-apply-replacements", str(caught.exception))
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int x = 0;\n")

    def test_tidy_file_apply_failure_reports_tool_output(self):
        tool = FakeTool.clang_tidy(
            str(self.root), self._fixes(), apply_exit_code=1,
            apply_stderr="merge boom")
        with self.assertRaises(StandardizeError) as caught:
            tidy_fixit.tidy_file(
                self._cfg(tool), str(self.source), None)
        message = str(caught.exception)
        self.assertIn("clang-apply-replacements", message)
        self.assertIn("merge boom", message)
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int x = 0;\n")

    def test_tidy_file_failure_uses_stderr_or_stdout(self):
        for stderr, stdout, expected in (("boom", "", "boom"),
                                         ("", "out", "out")):
            tool = FakeTool(str(self.root), name="clang-tidy",
                            exit_code=1, stderr=stderr, stdout=stdout)
            with self.assertRaises(StandardizeError) as caught:
                tidy_fixit.tidy_file(
                    self._cfg(tool), str(self.source), None)
            self.assertIn(expected, str(caught.exception))

    def test_tidy_file_passes_compile_dir_and_extra_args(self):
        tool = FakeTool.clang_tidy(str(self.root), self._fixes())
        result = tidy_fixit.tidy_file(
            self._cfg(tool, tidy_extra_args=["--extra-arg=-DFOO"]),
            str(self.source), str(self.root))
        self.assertEqual(result.replace(b"\r\n", b"\n"),
                         b"int x = 42;\n")
        arguments = json.loads(
            Path(tool.calls_path).read_text(encoding="utf-8").splitlines()[-1])
        self.assertIn("-p", arguments)
        self.assertIn("--extra-arg=-DFOO", arguments)

    def test_tidy_file_passes_explicit_config_file(self):
        config = self.root / "tools" / "checks.yaml"
        if not config.parent.is_dir():
            config.parent.mkdir(parents=True)
        config.write_text("Checks: '-*'\n", encoding="utf-8")
        tool = FakeTool.clang_tidy(str(self.root), "")
        cfg = self._cfg(tool, clang_tidy_config=str(config))
        tidy_fixit.tidy_file(cfg, str(self.source), None)
        # FakeTool 把 argv 记录成 JSON 行（Windows 路径反斜杠会转义），
        # 先 json.loads 还原成参数列表再按完整元素断言。
        calls = [json.loads(line) for line in
                 Path(tool.calls_path).read_text(
                     encoding="utf-8").splitlines() if line.strip()]
        arguments = [argument for call in calls for argument in call]
        self.assertIn("--config-file=" + str(config), arguments)
        self.assertFalse(any(
            argument.startswith("--config=") for argument in arguments))

class TestFrameworkHeaderAdvice(unittest.TestCase):
    """clang-tidy 失败诊断：框架/系统头文件错误给定向建议。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _error(self, path, message="invalid operands to binary expression"):
        return "{0}:21:5: error: {1} [clang-diagnostic-error]".format(
            path, message)

    def test_framework_header_errors_get_advice(self):
        output = "\n".join([
            self._error("/opt/qt-5.6.3/include/QtCore/qflags.h"),
            self._error("/opt/qt-5.6.3/include/QtGui/qwindowdefs.h"),
        ])
        advice = framework_header_advice([output], str(self.root), min_errors=1)
        self.assertIsNotNone(advice)
        self.assertIn("incompatible", advice)
        self.assertIn("clang_tidy = [", advice)

    def test_project_source_errors_do_not_get_advice(self):
        source = self.root / "src" / "a.cpp"
        output = "\n".join([self._error(str(source), "undeclared identifier"),
                             self._error(str(source), "expected ';'")])
        self.assertIsNone(
            framework_header_advice([output], str(self.root), min_errors=1))

    def test_relative_project_path_is_not_advised(self):
        output = self._error("src/a.cpp", "undeclared identifier")
        self.assertIsNone(
            framework_header_advice([output], str(self.root), min_errors=1))

    def test_majority_framework_errors_get_advice(self):
        source = self.root / "src" / "a.cpp"
        output = "\n".join([
            self._error("/usr/include/c++/13/bits/stl_vector.h"),
            self._error("/usr/include/c++/13/bits/stl_algobase.h"),
            self._error(str(source), "use of undeclared identifier"),
        ])
        self.assertIsNotNone(
            framework_header_advice([output], str(self.root), min_errors=1))

    def test_majority_project_errors_do_not_get_advice(self):
        source = self.root / "src" / "a.cpp"
        output = "\n".join([
            self._error("/usr/include/c++/13/bits/stl_vector.h"),
            self._error(str(source), "expected ';'"),
            self._error(str(source), "undeclared identifier"),
        ])
        self.assertIsNone(
            framework_header_advice([output], str(self.root), min_errors=1))

    def test_windows_framework_header_paths_get_advice(self):
        output = self._error(
            "C:\\msys64\\mingw64\\include\\QtCore\\qflags.h")
        self.assertIsNotNone(
            framework_header_advice([output], str(self.root), min_errors=1))

    def test_notes_and_warnings_do_not_trigger_advice(self):
        output = (
            "/opt/qt-5.6.3/include/QtCore/qflags.h:21:5: warning: something\n"
            "/opt/qt-5.6.3/include/QtCore/qflags.h:22:5: note: expanded from\n")
        self.assertIsNone(
            framework_header_advice([output], str(self.root), min_errors=1))

    def test_wrapped_failure_message_is_still_detected(self):
        output = (
            "clang-tidy failed for {0}/src/a.cpp: /opt/qt-5.6.3/include/"
            "QtCore/qflags.h:21:5: error: invalid operands to binary "
            "expression [clang-diagnostic-error]".format(self.root))
        self.assertIsNotNone(
            framework_header_advice([output], str(self.root), min_errors=1))

    def test_no_diagnostics_returns_none(self):
        self.assertIsNone(
            framework_header_advice(
                ["Error while processing x"], str(self.root), min_errors=1))
        self.assertIsNone(
            framework_header_advice([None], str(self.root), min_errors=1))


class TestWindowsMinGWTargetArguments(unittest.TestCase):
    """Windows 上 clang-tidy 的 MinGW target 参数走公共单实现。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        self.source = self.root / "src" / "main.cpp"
        self.source.write_text("int x = 0;\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _write_database(self, arguments):
        (self.root / "compile_commands.json").write_text(
            json.dumps([{
                "directory": str(self.root),
                "file": "src/main.cpp",
                "arguments": arguments,
            }]), encoding="utf-8")

    def _run(self, arguments, windows=True):
        """用给定数据库跑一次带假 clang-tidy 的 tidy_file，返回其 argv。"""
        self._write_database(arguments)
        tool = FakeTool(str(self.root), name="clang-tidy")
        cfg = {"root": str(self.root),
               "clang_tidy_path": tool.path,
               "clang_tidy_candidates": [tool.path],
               "tidy_extra_args": []}
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=windows):
            tidy_fixit.tidy_file(cfg, str(self.source), str(self.root))
        lines = Path(tool.calls_path).read_text(encoding="utf-8").splitlines()
        return json.loads(lines[-1])

    def test_mingw_compiler_gets_gnu_target(self):
        argv = self._run(["g++", "-c", "src/main.cpp"])
        self.assertIn("--extra-arg=--target=x86_64-w64-windows-gnu", argv)

    def test_i686_mingw_compiler_gets_i686_target(self):
        argv = self._run(["i686-w64-mingw32-g++", "-c", "src/main.cpp"])
        self.assertIn("--extra-arg=--target=i686-w64-windows-gnu", argv)

    def test_mingw_toolchain_root_gets_gcc_toolchain(self):
        (self.root / "mingw64" / "bin").mkdir(parents=True)
        (self.root / "mingw64" / "include").mkdir()
        compiler = str(self.root / "mingw64" / "bin" / "g++.exe")
        argv = self._run([compiler, "-c", "src/main.cpp"])
        toolchain = str(self.root / "mingw64").replace("\\", "/")
        self.assertIn("--extra-arg=--target=x86_64-w64-windows-gnu", argv)
        self.assertIn("--extra-arg=--gcc-toolchain=" + toolchain, argv)

    def test_msvc_and_clang_compilers_do_not_get_gnu_target(self):
        # clang++/clang-cl 也是 MSVC ABI，不能强加 GNU target；只对确认的
        # MinGW/GCC 编译器追加。
        for compiler in ("cl.exe", "clang-cl.exe", "clang++.exe"):
            argv = self._run([compiler, "-c", "src/main.cpp"])
            self.assertFalse(
                [item for item in argv if "--target=" in item],
                (compiler, argv))

    def test_posix_short_circuits_before_reading_database(self):
        # POSIX 上不需要 MinGW target，也不能为每个文件重复解析数据库。
        self._write_database(["g++", "-c", "src/main.cpp"])
        tool = FakeTool(str(self.root), name="clang-tidy")
        cfg = {"root": str(self.root),
               "clang_tidy_path": tool.path,
               "clang_tidy_candidates": [tool.path],
               "tidy_extra_args": []}
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=False):
            tidy_fixit.tidy_file(cfg, str(self.source), str(self.root))
        lines = Path(tool.calls_path).read_text(encoding="utf-8").splitlines()
        argv = json.loads(lines[-1])
        self.assertFalse([item for item in argv if "--target=" in item])


if __name__ == "__main__":
    unittest.main()
