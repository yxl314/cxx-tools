# -*- coding: utf-8 -*-
"""standardize/process 的单元测试。"""

from pathlib import Path
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


from cxx_tools.standardize import process
from cxx_tools.standardize.errors import StandardizeError
from tests.support.ci.fakes import FakeTool
from tests.support.native_io import expose_to_native_tools
from tests.support.requirements import needs_tool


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

    def test_header_comment_settings_reads_root_clang_format(self):
        """缺陷 S9：未显式配置时，项目根 .clang-format 的设置必须生效。"""
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: LLVM\nColumnLimit: 100\n"
            "AlignTrailingComments: false\n", encoding="utf-8")
        cfg = {"root": str(self.root), "clang_format_config": None}
        with mock.patch.object(process, "resolve_tool", return_value=None):
            self.assertEqual(
                process.header_comment_settings(cfg), (100, False))

    def test_header_comment_settings_uses_dump_config(self):
        """工具可用时用 --dump-config 读实际生效配置（含继承的默认值）。"""
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: LLVM\n", encoding="utf-8")
        # clang-format 21 的 --dump-config 用嵌套 Kind 表示该选项。
        dumped = ("ColumnLimit: 120\n"
                  "AlignTrailingComments:\n"
                  "  Kind:            Never\n"
                  "  OverEmptyLines:  0\n")
        cfg = {"root": str(self.root), "clang_format_config": None}
        fake_result = mock.Mock(returncode=0, stdout=dumped)
        with mock.patch.object(
                process, "resolve_tool", return_value="/fake/clang-format"), \
                mock.patch.object(
                    process, "run_command",
                    return_value=fake_result) as run_command:
            self.assertEqual(
                process.header_comment_settings(cfg), (120, False))
        command = run_command.call_args[0][0]
        self.assertIn("--dump-config", command)
        self.assertTrue(
            any(item.startswith("--assume-filename=") for item in command))

    def test_header_comment_settings_dump_config_nested_block_any_order(self):
        """clang-format 22/23：嵌套块里 Kind 不是首行也要能解析。

        22/23 的 ``AlignTrailingComments`` 块按字母序列出多个子键
        （``AlignPPAndNotPP`` 在 ``Kind`` 之前）。旧解析器要求 ``Kind`` 紧跟
        在键后的第一行，导致永远读不到 ``Never``、静默回退成
        ``AlignTrailingComments: true``（本地 clang-format 22 实测）。
        """
        for kind, expected in (("Never", False), ("Always", True)):
            cfg = {"root": str(self.root), "clang_format_config": None}
            dumped = ("ColumnLimit: 120\n"
                      "AlignTrailingComments:\n"
                      "  AlignPPAndNotPP: true\n"
                      "  Kind:            " + kind + "\n"
                      "  OverEmptyLines:  0\n")
            fake_result = mock.Mock(returncode=0, stdout=dumped)
            with mock.patch.object(
                    process, "resolve_tool",
                    return_value="/fake/clang-format"), \
                    mock.patch.object(
                        process, "run_command",
                        return_value=fake_result):
                self.assertEqual(
                    process.header_comment_settings(cfg), (120, expected))

    def test_header_comment_settings_uses_parent_dir_config(self):
        """R-01：配置在项目根之上（monorepo）时也必须读实际生效配置。

        旧实现先判断"项目根是否存在 .clang-format"，父目录配置会被早退成
        默认值 (0, False)，导致两个对齐器同时生效。
        """
        sub = self.root / "sub"
        sub.mkdir()
        dumped = ("ColumnLimit: 100\n"
                  "AlignTrailingComments:\n  Kind: Always\n")
        cfg = {"root": str(sub), "clang_format_config": None,
               "clang_format": "/fake/clang-format"}
        fake_result = mock.Mock(returncode=0, stdout=dumped)
        with mock.patch.object(
                process, "resolve_tool", return_value="/fake/clang-format"), \
                mock.patch.object(
                    process, "run_command",
                    return_value=fake_result) as run_command:
            self.assertEqual(
                process.header_comment_settings(cfg), (100, True))
        # 必须真的调用 dump-config（而不是按"根没有配置文件"早退）。
        command = run_command.call_args[0][0]
        self.assertIn("--dump-config", command)
        self.assertEqual(run_command.call_args[1].get("input_text"), "")

    @needs_tool("clang-format")
    def test_header_comment_settings_uses_real_parent_dir_config(self):
        """R-01（真实 clang-format）：父目录 .clang-format 的实际生效值。"""
        outer = self.root / "mono"
        (outer / "sub").mkdir(parents=True)
        (outer / ".clang-format").write_text(
            "BasedOnStyle: LLVM\nColumnLimit: 100\n"
            "AlignTrailingComments: false\n", encoding="utf-8")
        # Windows DLP 机器上 clang-format 读不到本进程写入的文件；先交给
        # cmd 复制一遍（POSIX/macOS 上是 no-op）。
        expose_to_native_tools(str(outer / ".clang-format"))
        cfg = {"root": str(outer / "sub"), "clang_format_config": None,
               "clang_format": "clang-format"}
        # 环境能力自检：部分 Windows 机器（企业 DLP/透明加密）上本进程写入
        # 的文件对 clang-format 进程不可读，--dump-config 直接报 YAML 错误。
        # 这种环境无法验证"真实 clang-format 读到父目录配置"，按环境限制
        # 跳过，而不是把环境问题误报成产品缺陷。
        probe = subprocess.run(
            ["clang-format",
             "--assume-filename=" + str(outer / "sub" / "probe.cpp"),
             "--dump-config"],
            cwd=str(outer / "sub"), capture_output=True)
        if probe.returncode != 0:
            self.skipTest(
                "环境限制：clang-format 无法读取本进程写入的 .clang-format")
        self.assertEqual(
            process.header_comment_settings(cfg), (100, False))

    def test_header_comment_settings_falls_back_when_dump_fails(self):
        """dump-config 不可执行时降级读根 .clang-format（明确降级路径）。"""
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: LLVM\nColumnLimit: 90\n", encoding="utf-8")
        cfg = {"root": str(self.root), "clang_format_config": None,
               "clang_format": "/fake/clang-format"}
        with mock.patch.object(
                process, "resolve_tool", return_value="/fake/clang-format"), \
                mock.patch.object(
                    process, "run_command",
                    side_effect=OSError("permission denied")):
            self.assertEqual(
                process.header_comment_settings(cfg), (90, True))

    def test_parse_comment_settings_accepts_all_align_forms(self):
        """旧单行/中间 Enabled/21 Kind 三种 dump 写法都要解析出同一语义。"""
        self.assertEqual(
            process._parse_comment_settings(
                "AlignTrailingComments: false\nColumnLimit: 90\n"),
            (90, False))
        self.assertEqual(
            process._parse_comment_settings(
                "AlignTrailingComments:\n  Enabled: true\n"
                "ColumnLimit: 90\n"),
            (90, True))
        self.assertEqual(
            process._parse_comment_settings(
                "AlignTrailingComments:\n  Kind: Never\n"
                "  OverEmptyLines: 0\nColumnLimit: 90\n"),
            (90, False))
        self.assertEqual(
            process._parse_comment_settings(
                "AlignTrailingComments:\n  Kind: Always\nColumnLimit: 0\n"),
            (0, True))

    def test_header_comment_settings_prefers_explicit_config(self):
        """显式 clang_format_config 优先，且不调用 --dump-config。"""
        tools = self.root / "tools"
        tools.mkdir()
        explicit = tools / "style.yaml"
        explicit.write_text(
            "ColumnLimit: 40\nAlignTrailingComments: false\n",
            encoding="utf-8")
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: LLVM\nColumnLimit: 100\n", encoding="utf-8")
        cfg = {"root": str(self.root),
               "clang_format_config": str(explicit)}
        with mock.patch.object(process, "run_command") as run_command:
            self.assertEqual(
                process.header_comment_settings(cfg), (40, False))
        run_command.assert_not_called()

    def test_header_comment_settings_defaults_without_config(self):
        cfg = {"root": str(self.root), "clang_format_config": None}
        with mock.patch.object(process, "resolve_tool", return_value=None):
            self.assertEqual(process.header_comment_settings(cfg), (0, False))

    def test_header_comment_settings_is_cached(self):
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: LLVM\nColumnLimit: 100\n", encoding="utf-8")
        cfg = {"root": str(self.root), "clang_format_config": None}
        fake_result = mock.Mock(returncode=0, stdout="ColumnLimit: 100\n")
        with mock.patch.object(
                process, "resolve_tool", return_value="/fake/clang-format"), \
                mock.patch.object(
                    process, "run_command",
                    return_value=fake_result) as run_command:
            process.header_comment_settings(cfg)
            process.header_comment_settings(cfg)
        self.assertEqual(run_command.call_count, 1)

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
        # 只有真正的 TU 解析失败（clang-tidy 的解析失败标记）才算失败：
        # WarningsAsErrors 下普通告警的非零退出码不算（V7）。
        tool = FakeTool.clang_tidy(
            str(self.root), "", exit_code=1,
            stderr="Error while processing main.cpp: boom")
        cfg = {"root": str(self.root), "tidy": True, "format": False,
               "clang_tidy_path": tool.path,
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

    def test_unexpected_header_step_error_keeps_exception_type(self):
        """并行 worker 里未预期的异常要带类型名，不能只剩一句消息。"""
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool.clang_format(str(self.root))
        cfg = self._cfg(tool.path)
        cfg["header_steps"] = True
        with mock.patch.object(process, "_apply_header_steps",
                               side_effect=RuntimeError("boom")):
            result = process.process_file(
                cfg, str(self.source), "main.cpp", None)
        self.assertFalse(result["ok"])
        self.assertIn("RuntimeError: boom", result["error"])

    def test_failed_result_keeps_domain_error_text(self):
        """领域异常文案原样保留；其它异常补类型名。"""
        self.assertEqual(
            "bad file",
            process._failed(
                "main.cpp", StandardizeError("bad file"))["error"])
        self.assertEqual(
            "RuntimeError: boom",
            process._failed("main.cpp", RuntimeError("boom"))["error"])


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
        """format=false 时不补跑，也不产生头文件改动。"""
        cfg = dict(self.cfg, format=False)
        original = self.header.read_bytes()
        self.assertEqual(
            0, process.finalize_header_steps(cfg, [str(self.header)]))
        self.assertEqual(self.header.read_bytes(), original)

    def test_skips_entirely_when_header_steps_disabled(self):
        """header_steps 默认 false：不补跑，也不产生头文件改动。"""
        cfg = dict(self.cfg)
        del cfg["header_steps"]
        original = self.header.read_bytes()
        self.assertEqual(
            0, process.finalize_header_steps(cfg, [str(self.header)]))
        self.assertEqual(self.header.read_bytes(), original)

    def test_rewrites_header_changed_by_external_commands(self):
        """开启时外部命令打乱的布局会被重新重排。"""
        broken = (
            b"class Widget\n{\npublic:\n  int value = 0;\n\n"
            b"  void run();\n};\n")
        self.header.write_bytes(broken)
        # 假 clang-format 原样回显，单独验证内部步骤补跑。
        cfg = dict(self.cfg, clang_format=FakeTool.clang_format(
            str(self.root)).path)
        rewritten = process.finalize_header_steps(cfg, [str(self.header)])
        self.assertEqual(rewritten, 1)
        after = self.header.read_bytes().decode("utf-8")
        self.assertLess(after.index("void run();"), after.index("int value"))

    def test_read_failure_is_wrapped(self):
        """读取头文件失败转成 StandardizeError，不泄漏 OSError。"""
        with mock.patch("builtins.open", side_effect=OSError("boom")):
            with self.assertRaises(StandardizeError):
                process.finalize_header_steps(
                    self.cfg, [str(self.header)])

    def test_non_headers_are_skipped(self):
        """非头文件不参与补跑。"""
        source = self.root / "main.cpp"
        source.write_text("int main(){return 0;}\n", encoding="utf-8")
        original = source.read_bytes()
        self.assertEqual(
            0, process.finalize_header_steps(self.cfg, [str(source)]))
        self.assertEqual(source.read_bytes(), original)

    def test_rewrite_is_atomic_and_keeps_file_mode(self):
        """写回用同目录临时文件 + 原子替换，并保留源文件权限位。"""
        os.chmod(str(self.header), 0o640)
        with mock.patch.object(
                process, "_apply_header_steps",
                side_effect=lambda _cfg, _path, text, _stats:
                text + "// touched\n"):
            self.assertEqual(
                1, process.finalize_header_steps(
                    self.cfg, [str(self.header)]))
        if os.name != "nt":
            self.assertEqual(0o640,
                             stat.S_IMODE(os.stat(str(self.header)).st_mode))
        self.assertEqual([], [name for name in os.listdir(str(self.root))
                              if name.startswith(".cxx-standardize-")])

    def test_failed_atomic_replace_leaves_original_content(self):
        """替换失败时源文件保持原样，且不留下临时文件。"""
        original = self.header.read_bytes()
        with mock.patch.object(
                process, "_apply_header_steps",
                side_effect=lambda _cfg, _path, text, _stats:
                text + "// touched\n"), \
                mock.patch(
                    "cxx_tools.standardize.process.os.replace",
                    side_effect=OSError("boom")):
            with self.assertRaises(StandardizeError):
                process.finalize_header_steps(self.cfg, [str(self.header)])
        self.assertEqual(original, self.header.read_bytes())
        self.assertEqual([], [name for name in os.listdir(str(self.root))
                              if name.startswith(".cxx-standardize-")])


if __name__ == "__main__":
    unittest.main()
