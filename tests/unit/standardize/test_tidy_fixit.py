# -*- coding: utf-8 -*-
"""standardize/tidy_fixit 的单元测试。"""

from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest import mock


from cxx_tools.common.process import CommandResult
from cxx_tools.standardize import pathkey, tidy_fixit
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

    def test_cross_file_fix_group_is_dropped_as_a_whole(self):
        """一条诊断的替换跨文件时整组丢弃：不许只改半边（H2S-02）。

        只应用"当前文件那半边"会写出声明没改、引用改了的半截工程；
        宁可少改，不可半改。
        """
        tool = FakeTool.clang_tidy(
            str(self.root),
            self._fixes(
                self._replacement("src/main.cpp", 8, 1, "42"),
                self._replacement("third_party/vendor.h", 22, 1, "9")))
        result = tidy_fixit.tidy_file(
            self._cfg(tool), str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 0;\n")
        self.assertEqual(self.other.read_text(encoding="utf-8"),
                         "inline int vendor() { return 2; }\n")

    def _capture_apply_yaml(self, tool):
        """跑一次 tidy_file，返回交给合并工具的 YAML 与被合并的副本内容。"""
        seen = {}
        real_run_command = tidy_fixit.run_command

        def run_command(command, cwd=None, **kwargs):
            if "clang-apply-replacements" in os.path.basename(command[0]):
                directory = command[1]
                seen["yaml"] = "".join(
                    Path(directory, name).read_text(encoding="utf-8")
                    for name in sorted(os.listdir(directory)))
                staged = Path(directory, "..", "files", "main.cpp")
                seen["staged_text"] = staged.read_text(encoding="utf-8")
                return CommandResult(list(command), 0, "", "", 0.0)
            return real_run_command(command, cwd, **kwargs)

        with mock.patch.object(tidy_fixit, "run_command",
                               side_effect=run_command):
            tidy_fixit.tidy_file(self._cfg(tool), str(self.source), None)
        return seen

    def test_apply_directory_only_references_staged_copy(self):
        """单文件诊断：交给合并工具的路径指向临时副本，不指向真实源码。"""
        seen = self._capture_apply_yaml(
            FakeTool.clang_tidy(str(self.root), self._fixes()))
        self.assertIn(os.path.join("files", "main.cpp"), seen["yaml"])
        self.assertNotIn(str(self.source), seen["yaml"])
        self.assertEqual(seen["staged_text"], "int x = 0;\n")

    def test_cross_file_group_never_points_at_real_sources(self):
        """跨文件诊断组被丢弃时，所有路径都改成占位路径（不碰真实文件）。"""
        tool = FakeTool.clang_tidy(
            str(self.root),
            self._fixes(
                self._replacement("src/main.cpp", 8, 1, "42"),
                self._replacement("third_party/vendor.h", 22, 1, "9")))
        seen = self._capture_apply_yaml(tool)
        self.assertIn("not-the-current-file", seen["yaml"])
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
        """真实失败（TU 解析失败标记）时错误信息带上工具输出。"""
        for stderr, stdout, expected in (
                ("Error while processing /x.cpp", "", "Error while processing"),
                ("", "clang-diagnostic-error: boom",
                 "clang-diagnostic-error")):
            tool = FakeTool(str(self.root), name="clang-tidy",
                            exit_code=1, stderr=stderr, stdout=stdout)
            with self.assertRaises(StandardizeError) as caught:
                tidy_fixit.tidy_file(
                    self._cfg(tool), str(self.source), None)
            self.assertIn(expected, str(caught.exception))

    def test_tidy_file_accepts_warnings_as_errors_exit_code(self):
        """V7：WarningsAsErrors 下 rc 非零但补丁有效时必须继续。"""
        tool = FakeTool.clang_tidy(
            str(self.root), self._fixes(), exit_code=1,
            stderr=("/src/main.cpp:1:5: error: invalid case style "
                    "[readability-identifier-naming,"
                    "-warnings-as-errors]\n"))
        result = tidy_fixit.tidy_file(
            self._cfg(tool), str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 42;\n")

    def test_tidy_file_nonzero_exit_without_fixes_is_not_a_failure(self):
        """非零 rc 但没有解析失败标记时按"没有修复"处理，不整体失败。"""
        tool = FakeTool(str(self.root), name="clang-tidy", exit_code=1,
                        stderr="/src/main.cpp:1:5: error: naming warning\n")
        result = tidy_fixit.tidy_file(
            self._cfg(tool), str(self.source), None)
        self.assertEqual(result.replace(b"\r\n", b"\n"), b"int x = 0;\n")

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

class TestParseFixYaml(unittest.TestCase):
    """fix YAML 解析：按诊断分组识别 Replacements 段。"""

    def test_parses_replacement_paths_per_diagnostic(self):
        text = (
            "---\n"
            "MainSourceFile:  '/p/a.cpp'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  readability-identifier-naming\n"
            "    DiagnosticMessage:\n"
            "      Message:         test\n"
            "      FilePath:        '/p/x.h'\n"
            "      FileOffset:      5\n"
            "      Replacements:\n"
            "        - FilePath:        '/p/a.cpp'\n"
            "          Offset:          5\n"
            "          Length:          7\n"
            "          ReplacementText: t_x\n"
            "        - FilePath:        '/p/x.h'\n"
            "          Offset:          9\n"
            "          Length:          7\n"
            "          ReplacementText: t_x\n"
            "    Level:           Warning\n"
            "  - DiagnosticName:  other\n"
            "    DiagnosticMessage:\n"
            "      Message:         no replacements\n"
            "      FilePath:        '/p/a.cpp'\n"
            "      FileOffset:      3\n"
            "      Replacements:    []\n"
            "    Level:           Warning\n"
            "...\n")
        main, groups = tidy_fixit.parse_fix_yaml(text)
        self.assertEqual(main, "/p/a.cpp")
        self.assertEqual(len(groups), 1)
        self.assertEqual([item[2] for item in groups[0]],
                         ["/p/a.cpp", "/p/x.h"])

    def test_ranges_and_block_scalar_are_not_replacement_paths(self):
        text = (
            "---\n"
            "MainSourceFile:  '/p/a.cpp'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  test\n"
            "    DiagnosticMessage:\n"
            "      Message:         test\n"
            "      FilePath:        '/p/a.cpp'\n"
            "      FileOffset:      3\n"
            "      Replacements:\n"
            "        - FilePath:        '/p/real.h'\n"
            "          Offset:          3\n"
            "          Length:          0\n"
            "          ReplacementText: |\n"
            "            - FilePath: '/p/fake.h'\n"
            "            int inserted;\n"
            "    Level:           Warning\n"
            "    Ranges:\n"
            "      - FilePath:        '/p/range.h'\n"
            "        FileOffset:      1\n"
            "        Length:          1\n"
            "...\n")
        _main, groups = tidy_fixit.parse_fix_yaml(text)
        self.assertEqual(len(groups), 1)
        self.assertEqual([item[2] for item in groups[0]], ["/p/real.h"])


class TestMergeExports(unittest.TestCase):
    """跨文件 tidy 合并：一条诊断的所有替换按文件分组应用。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        (self.root / "build").mkdir()
        self.header = self.root / "src" / "common.h"
        self.header.write_text("struct Common {\n    int v_count;\n};\n",
                               encoding="utf-8")
        self.source = self.root / "src" / "a.cpp"
        self.source.write_text(
            '#include "common.h"\n'
            "int use() { Common c; return c.v_count; }\n",
            encoding="utf-8")
        self.tool = FakeTool.clang_tidy(str(self.root), "")

    def tearDown(self):
        self._tmp.cleanup()

    def _cfg(self, **extra):
        cfg = {"root": str(self.root), "clang_tidy_path": self.tool.path,
               "clang_tidy_candidates": [self.tool.path],
               "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize"),
               "diff": str(self.root / "standardize.diff"),
               "exclude": [], "tidy_extra_args": []}
        cfg.update(extra)
        return cfg

    def _cross_file_yaml(self):
        """构造一条替换同时落在 a.cpp 与 common.h 的诊断。"""
        source_data = self.source.read_bytes()
        header_data = self.header.read_bytes()
        source_offset = source_data.rindex(b"v_count")
        header_offset = header_data.index(b"v_count")
        return (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  readability-identifier-naming\n"
            "    DiagnosticMessage:\n"
            "      Message:         naming\n"
            "      FilePath:        '{1}'\n"
            "      FileOffset:      {2}\n"
            "      Replacements:\n"
            "        - FilePath:        '{0}'\n"
            "          Offset:          {3}\n"
            "          Length:          7\n"
            "          ReplacementText: t_v_count\n"
            "        - FilePath:        '{1}'\n"
            "          Offset:          {2}\n"
            "          Length:          7\n"
            "          ReplacementText: t_v_count\n"
            "    Level:           Warning\n"
            "...\n").format(
                str(self.source), str(self.header), header_offset,
                source_offset)

    def test_cross_file_group_is_applied_to_every_target(self):
        merged = tidy_fixit.merge_exports(
            self._cfg(), [{"path": str(self.source),
                           "yamls": [self._cross_file_yaml()]}])
        changes = merged["changes"]
        self.assertEqual(len(changes), 2)
        self.assertIn(b"t_v_count",
                      changes[pathkey.file_key(
                          str(self.header.resolve()))]["updated"])
        self.assertIn(b"t_v_count",
                      changes[pathkey.file_key(
                          str(self.source.resolve()))]["updated"])
        # merge 阶段只写临时副本：源码保持原样，写入由暂存/apply 负责。
        self.assertEqual(self.header.read_text(encoding="utf-8"),
                         "struct Common {\n    int v_count;\n};\n")
        self.assertEqual(len(merged["changes"]), 2)

    def test_group_touching_excluded_file_is_dropped_as_a_whole(self):
        build_header = self.root / "build" / "generated.h"
        build_header.write_text("int v_count;\n", encoding="utf-8")
        yaml_text = self._cross_file_yaml().replace(
            str(self.header), str(build_header))
        merged = tidy_fixit.merge_exports(
            self._cfg(), [{"path": str(self.source), "yamls": [yaml_text]}])
        self.assertEqual(merged["changes"], {})
        self.assertEqual(merged["skipped_groups"], 1)
        self.assertTrue(merged["skipped_targets"])

    def test_crlf_file_gets_crlf_after_insertion(self):
        """H2S-05：clang-tidy 插入的裸 LF 行必须跟随 CRLF 文件的行尾。"""
        self.assertEqual(
            tidy_fixit._restore_line_endings(
                b"int a;\r\nint b;\r\n// inserted\nint c;\r\n",
                b"int a;\r\nint b;\r\nint c;\r\n"),
            b"int a;\r\nint b;\r\n// inserted\r\nint c;\r\n")
        # 纯 LF 文件保持 LF（不引入 CRLF）。
        self.assertEqual(
            tidy_fixit._restore_line_endings(
                b"int a;\n// inserted\nint c;\n", b"int a;\nint c;\n"),
            b"int a;\n// inserted\nint c;\n")
        # 混合行尾文件不猜：保持合并结果。
        mixed = b"int a;\r\nint b;\nint c;\r\n"
        self.assertEqual(
            tidy_fixit._restore_line_endings(
                b"int a;\r\nint b;\n// inserted\nint c;\r\n", mixed),
            b"int a;\r\nint b;\n// inserted\nint c;\r\n")

    def test_export_uses_header_filter_for_cross_file_fixes(self):
        tidy_fixit.export_fix_yaml(
            self._cfg(), str(self.source), None)
        arguments = json.loads(
            Path(self.tool.calls_path).read_text(
                encoding="utf-8").splitlines()[-1])
        self.assertIn("--header-filter=.*", arguments)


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


class TestMergeTargetIdentity(unittest.TestCase):
    """跨文件合并按文件身份去重：同一文件的两个拼写只落一个目标副本。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        self.source = self.root / "src" / "main.cpp"
        self.source.write_text("int x = 0;\n", encoding="utf-8")
        self.header = self.root / "src" / "common.h"
        self.header.write_text("#pragma once\nint v_count;\n",
                               encoding="utf-8")
        self.alias = self.root / "src" / "Common.h"
        try:
            os.link(str(self.header), str(self.alias))
        except OSError as exc:  # pragma: no cover - 文件系统限制
            self.skipTest("文件系统不支持硬链接: {0}".format(exc))
        self.tool = FakeTool.clang_tidy(str(self.root), "")
        self.cfg = {"root": str(self.root),
                    "clang_tidy_path": self.tool.path,
                    "build_dir": str(self.root / "build"),
                    "stage_dir": str(self.root / ".standardize"),
                    "diff": str(self.root / "standardize.diff")}

    def tearDown(self):
        self._tmp.cleanup()

    def _yaml(self, path):
        offset = self.header.read_bytes().index(b"v_count")
        return (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  readability-identifier-naming\n"
            "    DiagnosticMessage:\n"
            "      Message:         naming\n"
            "      FilePath:        '{1}'\n"
            "      FileOffset:      {2}\n"
            "      Replacements:\n"
            "        - FilePath:        '{1}'\n"
            "          Offset:          {2}\n"
            "          Length:          7\n"
            "          ReplacementText: t_v_count\n"
            "    Level:           Warning\n"
            "...\n").format(self.source, path, offset)

    def test_two_spellings_share_one_merge_target(self):
        merged = tidy_fixit.merge_exports(
            self.cfg,
            [{"path": str(self.source),
              "yamls": [self._yaml(str(self.header)),
                        self._yaml(str(self.alias))]}])
        self.assertEqual(merged["skipped_groups"], 0)
        self.assertEqual(len(merged["changes"]), 1)
        key = list(merged["changes"])[0]
        self.assertEqual(key, pathkey.file_key(str(self.header)))


class TestIsRealFailure(unittest.TestCase):
    """clang-tidy 失败判定与改名导出共用同一口径（V7）。"""

    def _result(self, returncode, stdout="", stderr=""):
        return CommandResult(["clang-tidy"], returncode, stdout, stderr, 0.0)

    def test_timeout_and_cannot_execute_are_failures(self):
        from cxx_tools.common.exit_codes import (EXIT_CANNOT_EXECUTE,
                                                 EXIT_COMMAND_MISSING,
                                                 EXIT_TIMEOUT)
        for returncode in (EXIT_TIMEOUT, EXIT_CANNOT_EXECUTE,
                           EXIT_COMMAND_MISSING):
            with self.subTest(returncode=returncode):
                self.assertTrue(tidy_fixit.is_real_failure(
                    self._result(returncode)))

    def test_parse_failure_markers_are_failures(self):
        self.assertTrue(tidy_fixit.is_real_failure(
            self._result(1, stderr="Error while processing /x.cpp")))
        self.assertTrue(tidy_fixit.is_real_failure(
            self._result(0, stdout="clang-diagnostic-error: boom")))

    def test_warnings_as_errors_exit_code_is_not_a_failure(self):
        result = self._result(
            1, stderr=("a.cpp:1:5: error: bad name "
                       "[readability-identifier-naming,"
                       "-warnings-as-errors]"))
        self.assertFalse(tidy_fixit.is_real_failure(result))


if __name__ == "__main__":
    unittest.main()
