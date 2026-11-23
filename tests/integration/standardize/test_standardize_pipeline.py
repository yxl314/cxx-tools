# -*- coding: utf-8 -*-
"""standardize 完整流程的集成测试（clang-format/clang-tidy 用假工具）。"""

from pathlib import Path
import contextlib
import io as io_module
import json
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.standardize import main
from tests.support.ci.fakes import FakeTool


def _run(args):
    out = io_module.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(args)
    return code, out.getvalue()


class TestStandardizePipeline(unittest.TestCase):
    """检查、diff、暂存、apply 与 tidy 的复合流程。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "src" / "main.cpp"
        if not self.source.parent.is_dir():
            os.makedirs(str(self.source.parent))
        self.source.write_text("int main(){return 0;}\n", encoding="utf-8")
        (self.root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                 encoding="utf-8")
        (self.root / ".clang-tidy").write_text("Checks: '-*'\n",
                                              encoding="utf-8")
        self.formatter = FakeTool.clang_format(
            str(self.root), replace=[["int main(){", "int main() {"]])

    def tearDown(self):
        self._tmp.cleanup()

    def _config(self, extra=""):
        path = self.root / "standardize.toml"
        path.write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\nformat = true\n'
            'clang_format = "{0}"\ndiff = "standardize.diff"\n'
            'stage_dir = ".standardize"\n{1}'.format(
                self.formatter.config_path, extra), encoding="utf-8")
        return path

    def test_check_then_apply_updates_source_only_on_apply(self):
        config = self._config()
        code, _output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertTrue((self.root / "standardize.diff").is_file())
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int main(){return 0;}\n")

        code, _output = _run(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 0)
        self.assertIn("int main() {", self.source.read_text(encoding="utf-8"))

    def test_apply_conflict_after_source_change_returns_two(self):
        _run(["--root", str(self.root)])
        self.source.write_text("int main(){return 9;}\n", encoding="utf-8")
        code, _output = _run(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 2)
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int main(){return 9;}\n")

    def test_format_tool_failure_returns_two_and_keeps_source(self):
        failing = FakeTool.clang_format(str(self.root), exit_code=1,
                                        stderr="boom")
        config = self.root / "standardize.toml"
        config.write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\nformat = true\n'
            'clang_format = "{0}"\n'.format(failing.config_path), encoding="utf-8")
        code, _output = _run(["--root", str(self.root)])
        self.assertEqual(code, 2)
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int main(){return 0;}\n")

    def test_tidy_applies_fix_only_for_target_file(self):
        (self.root / "src" / "proj.h").write_text(
            "inline int proj() { return 1; }\n", encoding="utf-8")
        third = self.root / "third_party" / "vendor.h"
        if not third.parent.is_dir():
            os.makedirs(str(third.parent))
        third.write_text("inline int vendor() { return 2; }\n",
                         encoding="utf-8")
        source_text = '#include "proj.h"\nint main() { return 0; }\n'
        self.source.write_bytes(source_text.encode("utf-8"))
        offset = source_text.index("return 0") + len("return ")
        fixes = (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  test\n"
            "    DiagnosticMessage:\n"
            "      Message:         test\n"
            "      FilePath:        'src/main.cpp'\n"
            "      FileOffset:      {1}\n"
            "      Replacements:\n"
            "        - FilePath:        'src/main.cpp'\n"
            "          Offset:          {1}\n"
            "          Length:          1\n"
            "          ReplacementText: '7'\n"
            "    Level:           Warning\n"
            "    BuildDirectory:  '{0}'\n"
            "...\n").format(self.root, offset)
        tidy = FakeTool.clang_tidy(str(self.root), fixes)
        build_dir = self.root / "build" / "std"
        if not build_dir.is_dir():
            os.makedirs(str(build_dir))
        (build_dir / "compile_commands.json").write_text(json.dumps([
            {"directory": str(self.root), "file": "src/main.cpp",
             "command": "c++ -I. -c src/main.cpp"}]), encoding="utf-8")
        config = self.root / "standardize.toml"
        config.write_text(
            '[standardize]\npaths = ["src"]\ntidy = true\nformat = false\n'
            'clang_tidy = "{0}"\nbuild_dir = "build/std"\n'
            'auto_compile_commands = false\ndiff = "standardize.diff"\n'
            'stage_dir = ".standardize"\n'.format(tidy.config_path), encoding="utf-8")
        code, _output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertEqual(third.read_text(encoding="utf-8"),
                         "inline int vendor() { return 2; }\n")
        code, _output = _run(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 0)
        self.assertIn("return 7;", self.source.read_text(encoding="utf-8"))

    def _fixes_yaml(self, offset, length, replacement):
        """构造只改一个位置的 clang-tidy fix YAML。"""
        return (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  test\n"
            "    DiagnosticMessage:\n"
            "      Message:         test\n"
            "      FilePath:        'src/main.cpp'\n"
            "      FileOffset:      {1}\n"
            "      Replacements:\n"
            "        - FilePath:        'src/main.cpp'\n"
            "          Offset:          {1}\n"
            "          Length:          {2}\n"
            "          ReplacementText: '{3}'\n"
            "    Level:           Warning\n"
            "    BuildDirectory:  '{0}'\n"
            "...\n").format(self.root, offset, length, replacement)

    def _tidy_build_dir(self):
        """创建带 compile_commands.json 的构建目录。"""
        build = self.root / "build" / "std"
        if not build.is_dir():
            os.makedirs(str(build))
        (build / "compile_commands.json").write_text(json.dumps([
            {"directory": str(self.root), "file": "src/main.cpp",
             "command": "c++ -I. -c src/main.cpp"}]), encoding="utf-8")
        return build

    def test_tidy_apply_false_keeps_tidy_changes_in_diff_only(self):
        source_text = "int a = 0;\nint b=0;\n"
        self.source.write_bytes(source_text.encode("utf-8"))
        offset = source_text.index("0")
        tidy = FakeTool.clang_tidy(
            str(self.root), self._fixes_yaml(offset, 1, "7"))
        formatter = FakeTool.clang_format(
            str(self.root), replace=[["int b=0;", "int b = 0;"]])
        build = self._tidy_build_dir()
        config = self.root / "standardize.toml"
        config.write_text(
            '[standardize]\npaths = ["src"]\ntidy = true\nformat = true\n'
            'tidy_apply = false\n'
            'clang_tidy = "{0}"\nclang_format = "{1}"\n'
            'build_dir = "build/std"\nauto_compile_commands = false\n'
            'diff = "standardize.diff"\nstage_dir = ".standardize"\n'.format(
                tidy.config_path, formatter.config_path), encoding="utf-8")
        code, _output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        diff_text = (self.root / "standardize.diff").read_text(
            encoding="utf-8")
        self.assertIn("int a = 7;", diff_text)
        self.assertIn("int b = 0;", diff_text)

        meta = json.loads((self.root / ".standardize" / "meta.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(len(meta["files"]), 1)
        stages = meta["files"][0]["stages"]
        self.assertTrue(stages["tidy"]["changed"])
        self.assertFalse(stages["tidy"]["applied"])
        self.assertTrue(stages["format"]["applied"])

        code, _output = _run(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 0)
        applied = self.source.read_text(encoding="utf-8")
        # format 改动被应用，tidy 改动只留在 diff 里。
        self.assertIn("int a = 0;", applied)
        self.assertNotIn("int a = 7;", applied)
        self.assertIn("int b = 0;", applied)

    def test_tidy_apply_false_only_tidy_change_is_report_only(self):
        source_text = "int x = 0;\n"
        self.source.write_bytes(source_text.encode("utf-8"))
        offset = source_text.index("0")
        tidy = FakeTool.clang_tidy(
            str(self.root), self._fixes_yaml(offset, 1, "7"))
        self._tidy_build_dir()
        config = self.root / "standardize.toml"
        config.write_text(
            '[standardize]\npaths = ["src"]\ntidy = true\nformat = false\n'
            'tidy_apply = false\nclang_tidy = "{0}"\n'
            'build_dir = "build/std"\nauto_compile_commands = false\n'
            'diff = "standardize.diff"\nstage_dir = ".standardize"\n'.format(
                tidy.config_path), encoding="utf-8")
        code, output = _run(["--root", str(self.root)])
        self.assertEqual(code, 0)
        self.assertIn("report-only: 1", output)
        diff_text = (self.root / "standardize.diff").read_text(
            encoding="utf-8")
        self.assertIn("int x = 7;", diff_text)
        meta = json.loads((self.root / ".standardize" / "meta.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(meta["files"], [])
        self.assertEqual(len(meta["report_only"]), 1)
        self.assertFalse(
            meta["report_only"][0]["stages"]["tidy"]["applied"])

        code, output = _run(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 0)
        self.assertIn("report-only changes not applied: 1", output)
        self.assertEqual(self.source.read_text(encoding="utf-8"),
                         "int x = 0;\n")

    def test_no_source_files_clears_stale_diff(self):
        (self.root / "empty").mkdir()
        self.source.unlink()
        stale = self.root / "standardize.diff"
        stale.write_text("old content\n", encoding="utf-8")
        config = self.root / "standardize.toml"
        config.write_text(
            '[standardize]\npaths = ["empty"]\ntidy = false\nformat = true\n'
            'clang_format = "{0}"\n'.format(self.formatter.config_path),
            encoding="utf-8")
        code, _output = _run(["--root", str(self.root)])
        self.assertEqual(code, 0)
        self.assertEqual(stale.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
