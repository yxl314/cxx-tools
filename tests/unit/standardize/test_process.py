# -*- coding: utf-8 -*-
"""standardize/process 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


from cxx_tools.standardize import process
from cxx_tools.standardize.errors import StandardizeError
from tests.support.ci.fakes import FakeTool


class TestProcess(unittest.TestCase):
    """单文件处理：只产出暂存结果、不写源文件。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "main.cpp"
        self.source.write_text("int main(){return 0;}\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _cfg(self, clang_format):
        return {"root": str(self.root), "tidy": False, "format": True,
                "clang_format": clang_format,
                "stage_dir": str(self.root / ".standardize"),
                "tidy_extra_args": []}

    def test_process_file_unchanged_when_tool_returns_same_text(self):
        tool = FakeTool.clang_format(str(self.root))
        result = process.process_file(
            self._cfg(tool.path), str(self.source), "main.cpp", None)
        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int main(){return 0;}\n")

    def test_process_file_changed_keeps_source_untouched(self):
        tool = FakeTool.clang_format(
            str(self.root), replace=[["int main(){", "int main() {"]])
        result = process.process_file(
            self._cfg(tool.path), str(self.source), "main.cpp", None)
        self.assertTrue(result["changed"])
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int main(){return 0;}\n")

    def _header_cfg(self, clang_format, header_steps=True, format=True):
        """构造头文件测试配置（默认显式开启 header_steps）。"""
        return {
            "root": str(self.root),
            "tidy": False,
            "format": format,
            "header_steps": header_steps,
            "clang_format": clang_format,
            "stage_dir": str(self.root / ".standardize"),
        }

    def test_process_file_runs_header_steps_when_enabled(self):
        header = self.root / "widget.hpp"
        # 固定用字节写入 LF：Path.write_text 默认按平台转换行尾，Windows 上
        # fixture 会变成 CRLF，导致下面的 '\n' 断言测到行尾差异而不是内部
        # 步骤行为。工具本身保留输入行尾（见下一个用例）。
        original = (
            b"class Widget\n{\npublic:\n  void run();\n\n"
            b"  int value = 0;\n};\n")
        header.write_bytes(original)
        tool = FakeTool.clang_format(str(self.root))
        result = process.process_file(
            self._header_cfg(tool.path), str(header), "widget.hpp", None)
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertIn(
            "public:\n  int value",
            result["result"].replace("\r\n", "\n"))
        self.assertEqual(
            result["header_steps"]["order_header_sections"],
            {"classes": 1, "skipped": 0})
        self.assertEqual(
            result["header_steps"]["align_comments"],
            {"members": 0, "doxygen": 0})
        self.assertIn("header_steps", result["stages"])
        self.assertEqual(header.read_bytes(), original)

    def test_process_file_skips_header_steps_by_default(self):
        """未写 header_steps（默认 false）时不重排、不对齐头文件。"""
        header = self.root / "widget.hpp"
        original = (
            b"class Widget\n{\npublic:\n  void run();\n\n"
            b"  int value = 0;\n};\n")
        header.write_bytes(original)
        tool = FakeTool.clang_format(str(self.root))
        cfg = self._header_cfg(tool.path, header_steps=False)
        # 模拟完全没有该键的旧配置/默认配置。
        del cfg["header_steps"]
        result = process.process_file(
            cfg, str(header), "widget.hpp", None)
        self.assertTrue(result["ok"])
        self.assertNotIn("header_steps", result["stages"])
        self.assertEqual(result["header_steps"], {})
        self.assertEqual(result["result"].replace("\r\n", "\n"),
                         original.decode("utf-8"))
        self.assertEqual(header.read_bytes(), original)
        # 假 clang-format 是文本模式的 Python 脚本，Windows 上会把 stdout 的
        # LF 转成 CRLF，导致 changed 被行尾差异触发；只在该平台外断言无改动。
        if sys.platform != "win32":
            self.assertFalse(result["changed"])

    def test_process_file_skips_header_steps_when_format_disabled(self):
        """header_steps=true 但 format=false 时整体跳过内部步骤。"""
        header = self.root / "widget.hpp"
        original = (
            b"class Widget\n{\npublic:\n  void run();\n\n"
            b"  int value = 0;\n};\n")
        header.write_bytes(original)
        cfg = self._header_cfg("clang-format", header_steps=True,
                               format=False)
        result = process.process_file(
            cfg, str(header), "widget.hpp", None)
        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])
        self.assertNotIn("header_steps", result["stages"])
        self.assertEqual(result["header_steps"], {})
        self.assertEqual(header.read_bytes(), original)

    def test_process_file_preserves_crlf_through_header_steps(self):
        header = self.root / "crlf_widget.hpp"
        original = (
            b"class Widget\r\n{\r\npublic:\r\n  void run();\r\n\r\n"
            b"  int value = 0;\r\n};\r\n")
        header.write_bytes(original)
        cfg = self._header_cfg("clang-format")
        # 假工具按文本读写 stdin，会顺手吞掉 CRLF；这里让 format 原样返回，
        # 单独验证内部步骤保留输入行尾。
        with mock.patch(
                "cxx_tools.standardize.process.format_text",
                side_effect=lambda _cfg, _path, text: text):
            result = process.process_file(
                cfg, str(header), "crlf_widget.hpp", None)
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        # 内部步骤保留输入行尾，不把 CRLF 强制改成 LF（与 header_steps/_text.py
        # 的 apply_preserving_newlines 约定一致）。
        self.assertIn("public:\r\n  int value", result["result"])
        self.assertNotIn("\n", result["result"].replace("\r\n", ""))
        self.assertEqual(header.read_bytes(), original)

    def _fixes_yaml(self, relative_path, offset, length, replacement):
        """构造只改一个位置的 clang-tidy fix YAML。"""
        return (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  test\n"
            "    DiagnosticMessage:\n"
            "      Message:         test\n"
            "      FilePath:        '{1}'\n"
            "      FileOffset:      {2}\n"
            "      Replacements:\n"
            "        - FilePath:        '{1}'\n"
            "          Offset:          {2}\n"
            "          Length:          {3}\n"
            "          ReplacementText: '{4}'\n"
            "    Level:           Warning\n"
            "    BuildDirectory:  '{0}'\n"
            "...\n").format(self.root, relative_path, offset, length,
                            replacement)

    def _stage_tools(self, original, tidy_replacement, format_pair):
        """构造 tidy + format 两个假工具和对应配置。"""
        from tests.support.ci.fakes import FakeTool
        self.source.write_bytes(original)
        offset = original.index(b"0")
        tidy = FakeTool.clang_tidy(
            str(self.root),
            self._fixes_yaml("main.cpp", offset, 1, tidy_replacement))
        formatter = FakeTool.clang_format(
            str(self.root), replace=[format_pair])
        cfg = {"root": str(self.root), "tidy": True, "format": True,
               "header_steps": True,
               "clang_tidy_path": tidy.path,
               "clang_format": formatter.config_path,
               "tidy_extra_args": [],
               "stage_dir": str(self.root / ".standardize")}
        return cfg

    def test_process_file_tracks_stage_attribution(self):
        cfg = self._stage_tools(
            b"int a = 0;\nint b = 0;\n", "7",
            ["int b = 0;", "int b =  0;"])
        result = process.process_file(
            cfg, str(self.source), "main.cpp", None)
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertTrue(result["apply_changed"])
        stages = result["stages"]
        self.assertIn("tidy", stages)
        self.assertIn("format", stages)
        self.assertIn("header_steps", stages)
        self.assertTrue(stages["tidy"]["changed"])
        self.assertNotEqual(stages["tidy"]["before_sha256"],
                            stages["tidy"]["after_sha256"])
        self.assertTrue(stages["tidy"]["applied"])
        self.assertTrue(stages["format"]["changed"])
        self.assertTrue(stages["format"]["applied"])
        self.assertFalse(stages["header_steps"]["changed"])
        self.assertEqual(result["entry"]["stages"], stages)

    def test_process_file_tidy_apply_false_keeps_tidy_out_of_stage(self):
        cfg = self._stage_tools(
            b"int a = 0;\nint b = 0;\n", "7",
            ["int b = 0;", "int b =  0;"])
        cfg["tidy_apply"] = False
        result = process.process_file(
            cfg, str(self.source), "main.cpp", None)
        self.assertTrue(result["changed"])
        self.assertTrue(result["apply_changed"])
        # 报告/diff 文本包含 tidy 修复；可应用文本不包含。
        self.assertIn("int a = 7;", result["result"])
        self.assertIn("int a = 0;", result["apply_result"])
        self.assertIn("int b =  0;", result["apply_result"])
        # 暂存文件内容同样只含 format 改动。
        staged = Path(cfg["stage_dir"]) / "stage" / "main.cpp"
        staged_text = staged.read_text(encoding="utf-8")
        self.assertIn("int a = 0;", staged_text)
        self.assertIn("int b =  0;", staged_text)
        self.assertFalse(result["stages"]["tidy"]["applied"])
        self.assertTrue(result["stages"]["format"]["applied"])

    def test_process_file_report_only_when_only_tidy_changes(self):
        from tests.support.ci.fakes import FakeTool
        original = b"int a = 0;\n"
        self.source.write_bytes(original)
        offset = original.index(b"0")
        tidy = FakeTool.clang_tidy(
            str(self.root), self._fixes_yaml("main.cpp", offset, 1, "7"))
        cfg = {"root": str(self.root), "tidy": True, "format": False,
               "clang_tidy_path": tidy.path,
               "tidy_extra_args": [], "tidy_apply": False,
               "stage_dir": str(self.root / ".standardize")}
        result = process.process_file(
            cfg, str(self.source), "main.cpp", None)
        self.assertTrue(result["changed"])
        self.assertFalse(result["apply_changed"])
        self.assertIsNone(result["entry"])
        self.assertFalse(result["stages"]["tidy"]["applied"])

    def test_process_file_unchanged_stage_hashes_are_equal(self):
        from tests.support.ci.fakes import FakeTool
        tidy = FakeTool.clang_tidy(str(self.root), "")
        formatter = FakeTool.clang_format(str(self.root))
        cfg = {"root": str(self.root), "tidy": True, "format": True,
               "header_steps": True,
               "clang_tidy_path": tidy.path,
               "clang_format": formatter.config_path,
               "tidy_extra_args": [],
               "stage_dir": str(self.root / ".standardize")}
        result = process.process_file(
            cfg, str(self.source), "main.cpp", None)
        self.assertFalse(result["changed"])
        self.assertFalse(result["apply_changed"])
        stages = result["stages"]
        self.assertFalse(stages["tidy"]["changed"])
        self.assertEqual(stages["tidy"]["before_sha256"],
                         stages["tidy"]["after_sha256"])
        self.assertFalse(stages["format"]["changed"])

    def test_process_file_header_steps_skip_non_header(self):
        tool = FakeTool.clang_format(str(self.root))
        result = process.process_file(
            self._header_cfg(tool.path), str(self.source), "main.cpp", None)
        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])
        self.assertEqual(result["header_steps"], {})

    def test_process_file_non_utf8_source_raises(self):
        bad = self.root / "bad.cpp"
        bad.write_bytes(b"\xff\n")
        with self.assertRaises(StandardizeError):
            process.process_file(self._cfg("clang-format"), str(bad),
                                 "bad.cpp", None)

    def test_process_file_tidy_failure_is_reported(self):
        tool = FakeTool.clang_tidy(str(self.root), "", exit_code=1,
                                   stderr="boom")
        cfg = {"root": str(self.root), "tidy": True, "format": False,
               "clang_tidy_candidates": [tool.path], "tidy_extra_args": [],
               "stage_dir": str(self.root / ".standardize")}
        result = process.process_file(cfg, str(self.source), "main.cpp", None)
        self.assertFalse(result["ok"])
        self.assertIn("boom", result["error"])

    def test_process_file_format_failure_is_reported(self):
        tool = FakeTool.clang_format(str(self.root), exit_code=1,
                                     stderr="boom")
        result = process.process_file(
            self._cfg(tool.path), str(self.source), "main.cpp", None)
        self.assertFalse(result["ok"])
        self.assertIn("boom", result["error"])


class TestFinalizeHeaderSteps(unittest.TestCase):
    """外部命令扩展之后的头文件内部步骤补跑。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.header = self.root / "widget.hpp"
        self.header.write_text("class A {};\n", encoding="utf-8")
        self.cfg = {"root": str(self.root), "tidy": False, "format": True,
                    "header_steps": True,
                    "clang_format": "clang-format",
                    "stage_dir": str(self.root / ".standardize"),
                    "tidy_extra_args": []}

    def tearDown(self):
        self._tmp.cleanup()

    def test_skips_entirely_when_format_disabled(self):
        """format=false 时不补跑，也不调用内部步骤。"""
        cfg = dict(self.cfg, format=False)
        with mock.patch.object(process, "_apply_header_steps") as steps:
            self.assertEqual(
                0, process.finalize_header_steps(cfg, [str(self.header)]))
            steps.assert_not_called()

    def test_skips_entirely_when_header_steps_disabled(self):
        """header_steps 默认 false：不补跑，也不产生头文件改动。"""
        cfg = dict(self.cfg)
        del cfg["header_steps"]
        original = self.header.read_bytes()
        with mock.patch.object(process, "_apply_header_steps") as steps:
            self.assertEqual(
                0, process.finalize_header_steps(cfg, [str(self.header)]))
            steps.assert_not_called()
        self.assertEqual(self.header.read_bytes(), original)

    def test_rewrites_header_changed_by_external_commands(self):
        """开启时外部命令打乱的布局会被重新重排。"""
        broken = (
            b"class Widget\n{\npublic:\n  int value = 0;\n\n"
            b"  void run();\n};\n")
        self.header.write_bytes(broken)
        # 假 clang-format 原样返回，单独验证内部步骤补跑。
        with mock.patch(
                "cxx_tools.standardize.process.format_text",
                side_effect=lambda _cfg, _path, text: text):
            rewritten = process.finalize_header_steps(
                self.cfg, [str(self.header)])
        self.assertEqual(rewritten, 1)
        after = self.header.read_bytes().decode("utf-8")
        self.assertLess(after.index("void run();"), after.index("int value"))

    def test_read_failure_is_wrapped(self):
        """读取头文件失败转成 StandardizeError，不泄漏 OSError。"""
        with mock.patch.object(
                process, "_read_bytes", side_effect=OSError("boom")):
            with self.assertRaises(StandardizeError):
                process.finalize_header_steps(
                    self.cfg, [str(self.header)])

    def test_non_headers_are_skipped(self):
        """非头文件不参与补跑。"""
        source = self.root / "main.cpp"
        source.write_text("int main(){return 0;}\n", encoding="utf-8")
        with mock.patch.object(process, "_apply_header_steps") as steps:
            self.assertEqual(
                0, process.finalize_header_steps(
                    self.cfg, [str(source)]))
            steps.assert_not_called()


if __name__ == "__main__":
    unittest.main()

    unittest.main()
