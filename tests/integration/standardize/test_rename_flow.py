# -*- coding: utf-8 -*-
"""改名流水线的集成测试（clang-tidy 用假工具）。"""

import contextlib
import io as io_module
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from cxx_tools.standardize.cli import main


_FAKE_SOURCE = '''# -*- coding: utf-8 -*-
import io
import json
import sys

SPEC = json.loads(io.open(@SPEC@, encoding="utf-8").read())
argv = sys.argv[1:]

if "--dump-config" in argv:
    sys.stdout.write(SPEC["dump_config"])
    sys.exit(0)


def _option(prefix):
    for item in argv:
        if item.startswith(prefix):
            return item.split("=", 1)[1]
    return None


target = _option("--export-fixes=")
if target is not None:
    tu = argv[-1]
    data = io.open(tu, "rb").read()
    needle = SPEC["pattern"].encode("utf-8")
    offsets = []
    start = 0
    while True:
        index = data.find(needle, start)
        if index < 0:
            break
        offsets.append(index)
        start = index + len(needle)
    quoted = "''" + SPEC["pattern"] + "''"
    message = "invalid case style for local variable " + quoted
    lines = ["---", "MainSourceFile:  '{0}'".format(tu), "Diagnostics:"]
    if not offsets:
        lines[-1] = "Diagnostics: []"
    for offset in offsets:
        lines.extend([
            "  - DiagnosticName:  readability-identifier-naming",
            "    DiagnosticMessage:",
            "      Message:         '" + message + "'",
            "      FilePath:        '{0}'".format(tu),
            "      FileOffset:      {0}".format(offset),
            "      Replacements:",
            "        - FilePath:        '{0}'".format(tu),
            "          Offset:          {0}".format(offset),
            "          Length:          {0}".format(len(needle)),
            "          ReplacementText: {0}".format(SPEC["replacement"]),
        ])
    io.open(target, "w", encoding="utf-8").write("\\n".join(lines) + "\\n")
    sys.exit(0)

if SPEC.get("detect_output"):
    sys.stdout.write(SPEC["detect_output"])
sys.exit(0)
'''


class FakeRenameTidy(object):
    """假的 clang-tidy：按 spec 导出命名修复或回显检测告警。"""

    def __init__(self, directory, pattern, replacement, dump_config,
                 detect_output=""):
        """安装假工具。

        Args:
            directory (str): 安装目录。
            pattern (str): 要被替换的标识符。
            replacement (str): 导出给产品的替换文本（带标记）。
            dump_config (str): ``--dump-config`` 的输出。
            detect_output (str): 检测模式的输出。
        """
        spec = os.path.join(directory, "rename-tidy.spec.json")
        script = os.path.join(directory, "rename-tidy.py")
        with io_module.open(spec, "w", encoding="utf-8") as stream:
            json.dump({"pattern": pattern, "replacement": replacement,
                       "dump_config": dump_config,
                       "detect_output": detect_output}, stream)
        with io_module.open(script, "w", encoding="utf-8") as stream:
            stream.write("#!{0}\n".format(sys.executable))
            stream.write(_FAKE_SOURCE.replace("@SPEC@", repr(spec)))
        if os.name == "nt":
            wrapper = os.path.join(directory, "rename-tidy.cmd")
            with io_module.open(wrapper, "w", encoding="utf-8",
                                newline="") as stream:
                stream.write('@"{0}" "{1}" %*'.format(
                    sys.executable, script))
            self.path = wrapper
        else:
            os.chmod(script, 0o755)
            self.path = script

    @property
    def config_path(self):
        """返回适合嵌入 TOML 的路径。"""
        return self.path.replace("\\", "/")


_DUMP = (
    "---\n"
    "Checks:          '-*,readability-identifier-naming'\n"
    "CheckOptions:\n"
    "  readability-identifier-naming.LocalVariablePrefix: ''\n"
    "  readability-identifier-naming.LocalVariableCase: lower_case\n")


def _run(args):
    """执行一次 CLI 调用。

    Args:
        args (list[str]): 命令行参数。

    Returns:
        tuple[int, str]: 退出码与合并后的输出。
    """
    out = io_module.StringIO()
    err = io_module.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(args)
    return code, out.getvalue() + err.getvalue()


class TestRenameFlow(unittest.TestCase):
    """改名模式的端到端行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self._old_cwd = os.getcwd()
        os.chdir(str(self.root))
        self.source = self.root / "src" / "a.cpp"
        self.header = self.root / "include" / "a.h"
        self.source.parent.mkdir(parents=True)
        self.header.parent.mkdir(parents=True)
        self.source.write_text(
            "int main() {\n  int v_total = 1;\n  return v_total;\n}\n",
            encoding="utf-8")
        self.header.write_text("#pragma once\nint helper();\n",
                               encoding="utf-8")
        self.build = self.root / "build"
        self.build.mkdir()
        (self.build / "compile_commands.json").write_text(json.dumps([
            {"directory": str(self.build),
             "file": str(self.source),
             "command": "g++ -I{0} -c {1}".format(
                 self.root / "include", self.source)},
        ]), encoding="utf-8")
        self.tidy = FakeRenameTidy(
            str(self.root), "v_total", "__cxx_rn_LocalVariable_v_total", _DUMP)
        self._write_config()

    def tearDown(self):
        os.chdir(str(self._old_cwd))
        self._tmp.cleanup()

    def _write_config(self, compile_command=None, swaps=None,
                      extra=""):
        if compile_command is None:
            command = [sys.executable, "-c", "import sys; sys.exit(0)"]
        else:
            command = compile_command
        swaps = swaps or [["LocalVariable", "v_", ""]]
        self.config = self.root / "standardize.toml"
        self.config.write_text(
            "[standardize]\n"
            'paths = ["src", "include"]\n'
            'build_dir = "build"\n'
            'auto_compile_commands = false\n'
            'stage_dir = ".standardize"\n'
            'diff = "standardize.diff"\n'
            'clang_tidy = "{0}"\n'
            "rename_swaps = {1}\n"
            "rename_compile = {2}\n"
            "{3}".format(
                self.tidy.config_path.replace("\\", "\\\\"),
                json.dumps(swaps), json.dumps(command), extra),
            encoding="utf-8")

    def _source_text(self):
        return self.source.read_text(encoding="utf-8")

    def test_dry_run_reports_changes_without_writing(self):
        code, output = _run(["--rename"])
        self.assertEqual(code, 1, output)
        self.assertEqual(
            self._source_text(),
            "int main() {\n  int v_total = 1;\n  return v_total;\n}\n")
        self.assertTrue((self.root / "rename.diff").is_file())
        self.assertIn("rename: dry run", output)

    def test_apply_renames_and_passes_gates(self):
        code, output = _run(["--rename", "--apply"])
        self.assertEqual(code, 0, output)
        self.assertEqual(
            self._source_text(),
            "int main() {\n  int total = 1;\n  return total;\n}\n")
        self.assertIn("naming violations: 0", output)
        self.assertIn("idempotent: yes", output)
        self.assertIn("compile gate passed", output)

    def test_multiple_kinds_run_in_separate_passes(self):
        # 假工具只产出 LocalVariable；Member 轮应被 kind 过滤为空并跳过，
        # LocalVariable 轮照常改名、过硬门禁。
        self._write_config(
            swaps=[["LocalVariable", "v_", ""], ["Member", "m_", "t_"]])
        code, output = _run(["--rename", "--apply"])
        self.assertEqual(code, 0, output)
        self.assertIn("rename LocalVariable: 2 replacement(s)", output)
        self.assertIn("compile gate passed", output)

    def test_already_compliant_project_is_a_noop(self):
        self.source.write_text("int main() { return 0; }\n", encoding="utf-8")
        code, output = _run(["--rename", "--apply"])
        self.assertEqual(code, 0, output)
        self.assertIn("already compliant", output)

    def test_compile_failure_rolls_back(self):
        failing = [sys.executable, "-c", "import sys; sys.exit(3)"]
        self._write_config(compile_command=failing)
        code, output = _run(["--rename", "--apply"])
        self.assertEqual(code, 2, output)
        self.assertEqual(
            self._source_text(),
            "int main() {\n  int v_total = 1;\n  return v_total;\n}\n")
        self.assertIn("rolled back", output)

    def test_missing_compile_command_refuses_apply(self):
        self._write_config(compile_command=[])
        code, output = _run(["--rename", "--apply"])
        self.assertEqual(code, 2, output)
        self.assertIn("rename_compile is not configured", output)
        self.assertIn("v_total", self._source_text())

    def test_rename_rejects_positional_paths(self):
        with self.assertRaises(SystemExit):
            _run(["--rename", "src"])

    def test_rename_rejects_keep_stage(self):
        with self.assertRaises(SystemExit):
            _run(["--rename", "--apply", "--keep-stage"])

    def test_unknown_kind_in_config_is_reported(self):
        self._write_config(swaps=[["Nope", "v_", ""]])
        code, output = _run(["--rename"])
        self.assertEqual(code, 2, output)
        self.assertIn("error:", output)

    def test_no_naming_rules_is_reported(self):
        self.tidy = FakeRenameTidy(
            str(self.root), "v_total", "__cxx_rn_LocalVariable_v_total",
            "---\nChecks: '-*'\nCheckOptions:\n")
        self._write_config()
        code, output = _run(["--rename"])
        self.assertEqual(code, 2, output)
        self.assertIn("no readability-identifier-naming rule", output)


if __name__ == "__main__":
    unittest.main()
