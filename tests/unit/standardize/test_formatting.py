# -*- coding: utf-8 -*-
"""standardize/formatting 的单元测试。"""

from pathlib import Path
import json
import tempfile
import unittest
from unittest import mock


from cxx_tools.common.process import CommandResult
from cxx_tools.standardize import formatting
from cxx_tools.standardize.errors import StandardizeError
from tests.support.ci.fakes import FakeTool


class TestFormatting(unittest.TestCase):
    """clang-format 适配层：透传文本、失败时报错。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "main.cpp"
        self.source.write_text("int main(){return 0;}\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_format_text_returns_tool_stdout(self):
        tool = FakeTool.clang_format(
            str(self.root), replace=[["int main(){", "int main() {"]])
        cfg = {"root": str(self.root), "clang_format": tool.path}
        result = formatting.format_text(
            cfg, str(self.source), "int main(){return 0;}\n")
        self.assertTrue(result.startswith("int main() {"))

    def test_format_text_repeats_until_stable(self):
        tool = FakeTool.clang_format(str(self.root))
        cfg = {"root": str(self.root), "clang_format": tool.path}
        with mock.patch.object(
                formatting, "run_command",
                side_effect=[
                    CommandResult(["clang-format"], 0, "one\n", "", 0.0),
                    CommandResult(["clang-format"], 0, "two\n", "", 0.0),
                    CommandResult(["clang-format"], 0, "two\n", "", 0.0),
                ]) as runner:
            result = formatting.format_text(cfg, str(self.source), "zero\n")
        self.assertEqual(result, "two\n")
        self.assertEqual(runner.call_count, 3)

    def test_format_text_stops_at_max_passes(self):
        tool = FakeTool.clang_format(str(self.root))
        cfg = {"root": str(self.root), "clang_format": tool.path}
        with mock.patch.object(
                formatting, "run_command",
                side_effect=[
                    CommandResult(["clang-format"], 0, "one\n", "", 0.0),
                    CommandResult(["clang-format"], 0, "two\n", "", 0.0),
                    CommandResult(["clang-format"], 0, "three\n", "", 0.0),
                    CommandResult(["clang-format"], 0, "four\n", "", 0.0),
                ]) as runner:
            result = formatting.format_text(cfg, str(self.source), "zero\n")
        self.assertEqual(result, "three\n")
        self.assertEqual(runner.call_count, formatting.MAX_FORMAT_PASSES)

    def test_format_text_passes_content_as_stdin_input(self):
        tool = FakeTool.clang_format(str(self.root))
        cfg = {"root": str(self.root), "clang_format": tool.path}
        with mock.patch.object(
                formatting, "run_command",
                return_value=CommandResult(
                    ["clang-format"], 0, "formatted\n", "", 0.0)) as runner:
            result = formatting.format_text(cfg, str(self.source), "raw\n")
        self.assertEqual(result, "formatted\n")
        first_call = runner.call_args_list[0]
        self.assertEqual(first_call.kwargs["input_text"], "raw\n")
        self.assertFalse(first_call.kwargs["normalize_newlines"])

    def test_validate_style_reports_invalid_config(self):
        tool = FakeTool.clang_format(
            str(self.root), exit_code=1, stderr="Unknown value for BasedOnStyle")
        cfg = {"root": str(self.root), "clang_format": tool.path}
        with self.assertRaisesRegex(
                StandardizeError, "invalid .clang-format"):
            formatting.validate_style(cfg, str(self.source))

    def _tool_calls(self, tool):
        """读取 FakeTool 记录的 argv 列表。

        FakeTool 把 argv 以 JSON 行格式落盘：Windows 路径里的反斜杠在 JSON
        文本中会被转义，直接对原始文本做子串断言会失败。这里先 json.loads
        还原成参数列表，再按完整参数元素比对（POSIX/Windows 一致）。
        """
        with open(tool.calls_path, "r", encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]

    def _tool_arguments(self, tool):
        """返回所有调用参数摊平后的列表。"""
        return [argument for call in self._tool_calls(tool)
                for argument in call]

    def test_format_text_uses_explicit_style_config(self):
        tool = FakeTool.clang_format(str(self.root))
        style = self.root / "tools" / "style.yaml"
        if not style.parent.is_dir():
            style.parent.mkdir(parents=True)
        style.write_text("BasedOnStyle: LLVM\n", encoding="utf-8")
        cfg = {"root": str(self.root), "clang_format": tool.path,
               "clang_format_config": str(style)}
        formatting.format_text(cfg, str(self.source), "int main() {}\n")
        self.assertIn("-style=file:" + str(style),
                      self._tool_arguments(tool))

    def test_format_text_without_explicit_config_has_no_style_arg(self):
        tool = FakeTool.clang_format(str(self.root))
        cfg = {"root": str(self.root), "clang_format": tool.path}
        formatting.format_text(cfg, str(self.source), "int main() {}\n")
        self.assertFalse(any(
            argument.startswith("-style=")
            for argument in self._tool_arguments(tool)))

    def test_validate_style_reads_explicit_config(self):
        tool = FakeTool.clang_format(str(self.root))
        style = self.root / "tools" / "style.yaml"
        if not style.parent.is_dir():
            style.parent.mkdir(parents=True)
        style.write_text("BasedOnStyle: LLVM\n", encoding="utf-8")
        cfg = {"root": str(self.root), "clang_format": tool.path,
               "clang_format_config": str(style)}
        formatting.validate_style(cfg, str(self.source))
        self.assertIn("-style=file:" + str(style),
                      self._tool_arguments(tool))

    def test_validate_style_reports_invalid_explicit_config(self):
        tool = FakeTool.clang_format(
            str(self.root), exit_code=1, stderr="bad config")
        style = self.root / "tools" / "style.yaml"
        if not style.parent.is_dir():
            style.parent.mkdir(parents=True)
        style.write_text("bad: [", encoding="utf-8")
        cfg = {"root": str(self.root), "clang_format": tool.path,
               "clang_format_config": str(style)}
        with self.assertRaisesRegex(
                StandardizeError, "invalid clang-format config"):
            formatting.validate_style(cfg, str(self.source))

    def test_format_text_missing_tool_raises(self):
        cfg = {"root": str(self.root),
               "clang_format": str(self.root / "missing-tool")}
        with self.assertRaises(StandardizeError):
            formatting.format_text(cfg, str(self.source), "x")

    def test_format_text_tool_failure_raises(self):
        tool = FakeTool.clang_format(str(self.root), exit_code=1,
                                     stderr="boom")
        cfg = {"root": str(self.root), "clang_format": tool.path}
        with self.assertRaises(StandardizeError):
            formatting.format_text(cfg, str(self.source), "x")


if __name__ == "__main__":
    unittest.main()
