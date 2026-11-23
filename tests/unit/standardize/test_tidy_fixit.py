# -*- coding: utf-8 -*-
"""standardize/tidy_fixit 的单元测试。"""

from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest import mock


from cxx_tools.standardize import tidy_fixit
from cxx_tools.standardize.errors import StandardizeError
from tests.support.ci.fakes import FakeTool


class TestTidyFixit(unittest.TestCase):
    """clang-tidy 导出的 fix 只应用到当前文件。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        self.source = self.root / "src" / "main.cpp"
        self.source.write_text("int x = 0;\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _fixes(self):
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
            "        - FilePath:        'src/main.cpp'\n"
            "          Offset:          8\n"
            "          Length:          1\n"
            "          ReplacementText: '42'\n"
            "        - FilePath:        'third_party/vendor.h'\n"
            "          Offset:          8\n"
            "          Length:          1\n"
            "          ReplacementText: '99'\n"
            "    Level:           Warning\n"
            "    BuildDirectory:  '{0}'\n"
            "...\n").format(self.root)

    def test_tidy_file_applies_only_current_file_fix(self):
        tool = FakeTool.clang_tidy(str(self.root), self._fixes())
        cfg = {"root": str(self.root), "clang_tidy_candidates": [tool.path],
               "tidy_extra_args": []}
        result = tidy_fixit.tidy_file(cfg, str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 42;\n")

    def test_tidy_file_missing_tool_raises(self):
        cfg = {"root": str(self.root),
               "clang_tidy_candidates": [str(self.root / "missing-tidy")],
               "tidy_extra_args": []}
        with self.assertRaises(StandardizeError):
            tidy_fixit.tidy_file(cfg, str(self.source), None)

    def _yaml(self, offset, length, text, file_path="src/main.cpp"):
        return (
            "---\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  test\n"
            "    DiagnosticMessage:\n"
            "      Replacements:\n"
            "        - FilePath:        '{0}'\n"
            "          Offset:          {1}\n"
            "          Length:          {2}\n"
            "          ReplacementText: '{3}'\n"
            "    BuildDirectory:  '{4}'\n"
            "...\n").format(file_path, offset, length, text, self.root)

    def test_tidy_file_passes_compile_dir_and_extra_args(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy",
                        fixes_yaml=self._yaml(8, 1, "7"))
        cfg = {"root": str(self.root), "clang_tidy_candidates": [tool.config_path],
               "tidy_extra_args": ["--extra-arg=-DFOO"]}
        result = tidy_fixit.tidy_file(cfg, str(self.source), str(self.root))
        self.assertEqual(result.replace(b"\r\n", b"\n"),
                         b"int x = 7;\n")
        calls = Path(tool.calls_path).read_text(encoding="utf-8")
        self.assertIn("-p", calls)
        self.assertIn("--extra-arg=-DFOO", calls)

    def test_tidy_file_without_fixes_returns_original(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy")
        cfg = {"root": str(self.root), "clang_tidy_candidates": [tool.config_path],
               "tidy_extra_args": []}
        result = tidy_fixit.tidy_file(cfg, str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 0;\n")

    def test_tidy_file_reads_fixes_directory(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy",
                        fixes_yaml=self._yaml(8, 1, "7"), fixes_dir=True)
        cfg = {"root": str(self.root), "clang_tidy_candidates": [tool.config_path],
               "tidy_extra_args": []}
        result = tidy_fixit.tidy_file(cfg, str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"),
                         b"int x = 7;\n")

    def test_tidy_file_failure_uses_stderr_or_stdout(self):
        from tests.support.ci.fakes import FakeTool
        for stderr, stdout, expected in (("boom", "", "boom"),
                                         ("", "out", "out")):
            tool = FakeTool(str(self.root), name="clang-tidy",
                            exit_code=1, stderr=stderr, stdout=stdout)
            cfg = {"root": str(self.root),
                   "clang_tidy_candidates": [tool.config_path],
                   "tidy_extra_args": []}
            with self.assertRaises(StandardizeError) as caught:
                tidy_fixit.tidy_file(cfg, str(self.source), None)
            self.assertIn(expected, str(caught.exception))

    def test_tidy_file_invalid_fix_raises(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy",
                        fixes_yaml=self._yaml(0, 9999, "x"))
        cfg = {"root": str(self.root), "clang_tidy_candidates": [tool.config_path],
               "tidy_extra_args": []}
        with self.assertRaises(StandardizeError):
            tidy_fixit.tidy_file(cfg, str(self.source), None)

    def test_tidy_file_skips_non_yaml_files_in_fixes_directory(self):
        import io as io_module
        import os
        from unittest import mock
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy",
                        fixes_yaml=self._yaml(8, 1, "7"), fixes_dir=True)
        cfg = {"root": str(self.root), "clang_tidy_candidates": [tool.config_path],
               "tidy_extra_args": []}
        real_listdir = os.listdir

        def fake_listdir(path):
            names = real_listdir(path)
            extra = os.path.join(path, "notes.txt")
            if not os.path.exists(extra):
                with io_module.open(extra, "w", encoding="utf-8") as stream:
                    stream.write("x")
            return list(names) + ["notes.txt"]

        with mock.patch("cxx_tools.standardize.tidy_fixit.os.listdir",
                        side_effect=fake_listdir), mock.patch(
                "cxx_tools.standardize.tidy_fixit.os.path.basename",
                wraps=os.path.basename) if False else mock.patch.object(
                os, "listdir", side_effect=fake_listdir):
            result = tidy_fixit.tidy_file(cfg, str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 7;\n")

    def test_tidy_file_passes_explicit_config_file(self):
        from tests.support.ci.fakes import FakeTool
        config = self.root / "tools" / "checks.yaml"
        if not config.parent.is_dir():
            config.parent.mkdir(parents=True)
        config.write_text("Checks: '-*'\n", encoding="utf-8")
        tool = FakeTool.clang_tidy(str(self.root), "")
        cfg = {"root": str(self.root), "clang_tidy_candidates": [tool.config_path],
               "clang_tidy_config": str(config), "tidy_extra_args": []}
        tidy_fixit.tidy_file(cfg, str(self.source), None)
        # FakeTool 把 argv 记录成 JSON 行（Windows 路径反斜杠会转义），
        # 先 json.loads 还原成参数列表再按完整元素断言。
        with open(tool.calls_path, "r", encoding="utf-8") as stream:
            calls = [json.loads(line) for line in stream if line.strip()]
        arguments = [argument for call in calls for argument in call]
        self.assertIn("--config-file=" + str(config), arguments)
        self.assertFalse(any(
            argument.startswith("--config=") for argument in arguments))

    def test_tidy_file_resolves_clang_tidy_candidates(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool.clang_tidy(str(self.root), "")
        cfg = {"root": str(self.root),
               "clang_tidy_candidates": ["cxx-ci-missing-tidy",
                                         tool.config_path],
               "tidy_extra_args": []}
        result = tidy_fixit.tidy_file(cfg, str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 0;\n")

    def test_tidy_file_reports_all_missing_candidates(self):
        cfg = {"root": str(self.root),
               "clang_tidy_candidates": ["cxx-ci-missing-a",
                                         "cxx-ci-missing-b"]}
        with self.assertRaises(StandardizeError) as caught:
            tidy_fixit.tidy_file(cfg, str(self.source), None)
        self.assertIn("cxx-ci-missing-a, cxx-ci-missing-b",
                      str(caught.exception))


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
        advice = tidy_fixit.framework_header_advice(output, str(self.root))
        self.assertIsNotNone(advice)
        self.assertIn("incompatible", advice)
        self.assertIn("clang_tidy = [", advice)

    def test_project_source_errors_do_not_get_advice(self):
        source = self.root / "src" / "a.cpp"
        output = "\n".join([self._error(str(source), "undeclared identifier"),
                             self._error(str(source), "expected ';'")])
        self.assertIsNone(
            tidy_fixit.framework_header_advice(output, str(self.root)))

    def test_relative_project_path_is_not_advised(self):
        output = self._error("src/a.cpp", "undeclared identifier")
        self.assertIsNone(
            tidy_fixit.framework_header_advice(output, str(self.root)))

    def test_majority_framework_errors_get_advice(self):
        source = self.root / "src" / "a.cpp"
        output = "\n".join([
            self._error("/usr/include/c++/13/bits/stl_vector.h"),
            self._error("/usr/include/c++/13/bits/stl_algobase.h"),
            self._error(str(source), "use of undeclared identifier"),
        ])
        self.assertIsNotNone(
            tidy_fixit.framework_header_advice(output, str(self.root)))

    def test_majority_project_errors_do_not_get_advice(self):
        source = self.root / "src" / "a.cpp"
        output = "\n".join([
            self._error("/usr/include/c++/13/bits/stl_vector.h"),
            self._error(str(source), "expected ';'"),
            self._error(str(source), "undeclared identifier"),
        ])
        self.assertIsNone(
            tidy_fixit.framework_header_advice(output, str(self.root)))

    def test_windows_framework_header_paths_get_advice(self):
        output = self._error(
            "C:\\msys64\\mingw64\\include\\QtCore\\qflags.h")
        self.assertIsNotNone(
            tidy_fixit.framework_header_advice(output, str(self.root)))

    def test_notes_and_warnings_do_not_trigger_advice(self):
        output = (
            "/opt/qt-5.6.3/include/QtCore/qflags.h:21:5: warning: something\n"
            "/opt/qt-5.6.3/include/QtCore/qflags.h:22:5: note: expanded from\n")
        self.assertIsNone(
            tidy_fixit.framework_header_advice(output, str(self.root)))

    def test_wrapped_failure_message_is_still_detected(self):
        output = (
            "clang-tidy failed for {0}/src/a.cpp: /opt/qt-5.6.3/include/"
            "QtCore/qflags.h:21:5: error: invalid operands to binary "
            "expression [clang-diagnostic-error]".format(self.root))
        self.assertIsNotNone(
            tidy_fixit.framework_header_advice(output, str(self.root)))

    def test_no_diagnostics_returns_none(self):
        self.assertIsNone(
            tidy_fixit.framework_header_advice("Error while processing x", str(self.root)))
        self.assertIsNone(tidy_fixit.framework_header_advice(None, str(self.root)))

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
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy")
        cfg = {"root": str(self.root),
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
        # 行为收敛：旧实现只排除 cl 一个名字，clang++/clang-cl 也会被强加
        # GNU target；现在只对确认的 MinGW/GCC 编译器追加。
        for compiler in ("cl.exe", "clang-cl.exe", "clang++.exe"):
            argv = self._run([compiler, "-c", "src/main.cpp"])
            self.assertFalse(
                [item for item in argv if "--target=" in item],
                (compiler, argv))

    def test_posix_short_circuits_before_reading_database(self):
        # POSIX 上不需要 MinGW target，也不能为每个文件重复解析数据库。
        self._write_database(["g++", "-c", "src/main.cpp"])
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy")
        cfg = {"root": str(self.root),
               "clang_tidy_candidates": [tool.path],
               "tidy_extra_args": []}
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=False), \
                mock.patch("cxx_tools.standardize.tidy_fixit."
                           "database_compiler") as compiler:
            tidy_fixit.tidy_file(cfg, str(self.source), str(self.root))
        compiler.assert_not_called()
        lines = Path(tool.calls_path).read_text(encoding="utf-8").splitlines()
        argv = json.loads(lines[-1])
        self.assertFalse([item for item in argv if "--target=" in item])


if __name__ == "__main__":
    unittest.main()
