# -*- coding: utf-8 -*-
"""集成：检查项执行流程（clang-tidy / PMD CPD / compat）。"""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.audit.cli import main
from tests.support.audit.cli_flow import run_cli, read_summary, write_tidy_tool
from tests.support.audit.fakes import (fake_tool_env, write_fake_python_tool,
                                       write_fake_tool)
from tests.support.audit.project import prepare_project, write_text
from tests.support.audit.project import temp_project

DISABLED = ("[tidy]\n[cpd]\n"
            "[asan]\n[debug]\n")

TIDY = """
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

CPD = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[compat]
[asan]
[debug]

[cpd]
dirs = ["src"]
report = "reports/cpd.txt"
"""

ALL_PASS = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[compat]
rules = ["enum_class"]
report = "reports/compat.txt"

[tidy]
[cpd]
dirs = ["src"]
report = "reports/cpd.txt"
[asan]
[debug]
[ubsan]
"""

COMPAT = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[compat]
rules = ["enum_class"]
report = "reports/compat.txt"

[tidy]
[cpd]
[asan]
[debug]
"""

def _write_pmd_tools(bin_dir, body, batch_body=None):
    """写假 pmd；Windows 上 pmd.bat 启动器还要求 PATH 里有 java。"""
    write_fake_tool(bin_dir, "pmd", body, batch_body)
    if os.name == "nt":
        write_fake_tool(bin_dir, "java", "exit 0\n")

def _tidy_project(root, fail_on_warnings=True, extra_source=None):
    """准备 tidy 集成工程。"""
    prepare_project(root)
    if extra_source:
        write_text(root / "src" / extra_source, "int other;\n")
    entry = [{
        "directory": str(root),
        "file": str(root / "src" / "a.cpp"),
        "command": "c++ -c src/a.cpp",
    }]
    write_text(root / "compile_commands.json", json.dumps(entry))
    return write_text(
        root / "audit.toml",
        TIDY.format(fail_on_warnings=str(fail_on_warnings).lower()))

class TestChecksFlow(unittest.TestCase):
    """检查项经 CLI 入口的完整数据流。"""

    def test_cli_tidy_warning_returns_1_and_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=True)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(
                bin_dir, "clang-tidy",
                'echo "src/a.cpp:1:1: warning: fake [check]"\nexit 0\n',
                'echo "src/a.cpp:1:1: warning: fake [check]"\r\nexit 0')
            code = run_cli(["-c", str(path), "tidy"], bin_dir)
            self.assertEqual(code, 1)
            self.assertTrue((root / "reports" / "clang-tidy.txt").is_file())

    def test_cli_tidy_skips_files_outside_compile_db(self):
        # 传给 clang-tidy 的 argv 是外部工具调用契约：只应包含编译库里的 TU。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=False,
                                 extra_source="b.cpp")
            calls, bin_dir = write_tidy_tool(root)
            code = run_cli(["-c", str(path), "tidy"], bin_dir)
            invoked = calls.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("a.cpp", invoked)
        self.assertNotIn("b.cpp", invoked)

    def test_cli_tidy_generates_config_without_project_tidy_file(self):
        # 项目根没有 .clang-tidy；argv 里的 --config 应来自 cxx_tools.audit 组开关。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=False)
            write_text(
                root / "audit.toml",
                '[project]\nname = "demo"\nroot = "."\n'
                'build_system = "cmake"\ntarget = "demo"\n'
                '[tidy]\n'
                'compile_commands = "compile_commands.json"\n'
                'fail_on_warnings = false\n'
                '[tidy.groups]\nnull_pointer = true\n'
                '[compat]\n[cpd]\n'
                '[asan]\n[debug]\n')
            calls, bin_dir = write_tidy_tool(root)
            code = run_cli(["-c", str(path), "tidy"], bin_dir)
            invoked = calls.read_text(encoding="utf-8")
            self.assertFalse((root / ".clang-tidy").exists())
        self.assertEqual(code, 0)
        self.assertIn("--config-file=", invoked)
        self.assertIn("clang-analyzer-core.NullDereference", invoked)
        self.assertIn("SystemHeaders", invoked)

    def test_cli_tidy_uses_first_available_candidate(self):
        # #[tidy].clang_tidy 数组按序探测：clang-tidy-17 不存在时用 clang-tidy。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _tidy_project(root, fail_on_warnings=False)
            text = path.read_text(encoding="utf-8").replace(
                "[tidy]\n",
                "[tidy]\n"
                'clang_tidy = ["clang-tidy-17", "clang-tidy"]\n')
            path.write_text(text, encoding="utf-8")
            calls, bin_dir = write_tidy_tool(root)
            code = run_cli(["-c", str(path), "tidy"], bin_dir)
            invoked = calls.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("--config-file=", invoked)

    def test_cli_cpd_duplicate_returns_1_and_writes_structured_report(self):
        # 文本回退路径的端到端验证（假 pmd 只输出文本，XML 解析失败后锚定解析）。
        with temp_project() as root:
            path = write_text(root / "audit.toml", CPD)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _write_pmd_tools(
                bin_dir,
                "echo 'Found a 5 line (20 tokens) duplication in the following files: '\n"
                "echo 'Starting at line 1 of src/a.cpp'\n"
                "echo 'Starting at line 3 of src/b.cpp'\n"
                "exit 0\n",
                "echo Found a 5 line (20 tokens) duplication in the following files:\r\n"
                "echo Starting at line 1 of src/a.cpp\r\n"
                "echo Starting at line 3 of src/b.cpp\r\n"
                "exit 0")
            code = run_cli(["-c", str(path), "compat", "cpd"], bin_dir)
            report = (root / "reports" / "cpd.txt").read_text(encoding="utf-8")
            summary = read_summary(root)
        self.assertEqual(code, 1)
        self.assertIn("重复组=1", report)
        self.assertIn("20 tokens / 5 行", report)
        self.assertIn("- src/a.cpp:1", report)
        self.assertIn("- src/b.cpp:3", report)
        self.assertIn("## 附录：原始 PMD 输出", report)
        entry = next(item for item in summary["checks"] if item["name"] == "cpd")
        self.assertFalse(entry["ok"])
        self.assertIn("重复组=1", entry["summary"])
        details = json.loads(entry["details"])
        self.assertTrue(details["duplicate"])
        self.assertEqual(details["duplicate_groups"], 1)
        self.assertEqual(details["groups"][0]["occurrences"],
                         [{"file": "src/a.cpp", "start_line": 1},
                          {"file": "src/b.cpp", "start_line": 3}])

    @unittest.skipIf(os.name == "nt",
                     "假 pmd 用 Python 脚本模拟 XML 输出，仅 POSIX 可直接执行")
    def test_cli_cpd_xml_output_is_parsed_and_sorted(self):
        # 结构化 XML 路径的端到端验证：解析组、按规模排序、summary 带组数。
        with temp_project() as root:
            path = write_text(root / "audit.toml", CPD)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<pmd-cpd xmlns="https://pmd-code.org/schema/cpd-report" '
                'version="1.0.0">\n'
                '<file path="src/a.cpp" totalNumberOfTokens="40"/>\n'
                '<file path="src/b.cpp" totalNumberOfTokens="40"/>\n'
                '<duplication lines="2" tokens="10">'
                '<file path="src/a.cpp" line="9"/>'
                '<file path="src/b.cpp" line="1"/></duplication>\n'
                '<duplication lines="7" tokens="40">'
                '<file path="src/a.cpp" line="1"/>'
                '<file path="src/b.cpp" line="3"/></duplication>\n'
                '</pmd-cpd>\n')
            write_fake_python_tool(
                bin_dir, "pmd",
                "import sys\nsys.stdout.write({0!r})\n".format(xml))
            code = run_cli(["-c", str(path), "compat", "cpd"], bin_dir)
            report = (root / "reports" / "cpd.txt").read_text(encoding="utf-8")
            summary = read_summary(root)
        self.assertEqual(code, 1)
        orders = [line for line in report.splitlines() if line.startswith("### ")]
        self.assertEqual(orders, ["### 1. 40 tokens / 7 行", "### 2. 10 tokens / 2 行"])
        entry = next(item for item in summary["checks"] if item["name"] == "cpd")
        self.assertIn("重复组=2", entry["summary"])
        self.assertIn("最大=40 tokens / 7 行", entry["summary"])
        details = json.loads(entry["details"])
        self.assertEqual(details["parse_mode"], "xml")
        self.assertEqual(details["duplicate_groups"], 2)
        self.assertEqual([group["tokens"] for group in details["groups"]],
                         [40, 10])

    @unittest.skipIf(os.name == "nt",
                     "假 pmd 用 Python 脚本模拟 XML 输出，仅 POSIX 可直接执行")
    def test_cli_cpd_command_failure_is_not_reported_as_no_duplicates(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", CPD)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_python_tool(
                bin_dir, "pmd",
                "import sys\n"
                "sys.stderr.write('[error] cannot start JVM')\n"
                "sys.exit(5)\n")
            code = run_cli(["-c", str(path), "cpd"], bin_dir)
            report = (root / "reports" / "cpd.txt").read_text(encoding="utf-8")
        self.assertEqual(code, 1)
        self.assertIn("未判定", report)
        self.assertIn("cannot start JVM", report)

    def test_cli_compat_violation_returns_1_and_writes_report(self):
        with temp_project() as root:
            write_text(root / "src" / "a.cpp",
                       "enum class Color { Red };\n")
            path = write_text(root / "audit.toml", COMPAT)
            with redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "compat"])
            self.assertEqual(code, 1)
            self.assertTrue((root / "reports" / "compat.txt").is_file())

    def test_cli_combined_checks_pass_returns_0_and_writes_summary(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", ALL_PASS)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _write_pmd_tools(
                bin_dir,
                "printf '<pmd-cpd></pmd-cpd>\\n'\nexit 0\n",
                "echo ^<pmd-cpd^>^</pmd-cpd^>\r\nexit /b 0\r\n")
            code = run_cli(["-c", str(path), "compat", "cpd"], bin_dir)
            summary = read_summary(root)
        self.assertEqual(code, 0)
        self.assertTrue(summary["ok"])
        cpd_entry = next(item for item in summary["checks"]
                         if item["name"] == "cpd")
        self.assertFalse(cpd_entry["skipped"])

    def test_cli_single_check_after_combination_invalidates_stale_summary(self):
        # NA-4：组合运行写过 summary 后，单项运行必须失效旧 summary，
        # 否则 CI 读到的仍是上一次组合/all 的判定。
        with temp_project() as root:
            path = write_text(root / "audit.toml", ALL_PASS)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _write_pmd_tools(
                bin_dir,
                "printf '<pmd-cpd></pmd-cpd>\\n'\nexit 0\n",
                "echo ^<pmd-cpd^>^</pmd-cpd^>\r\nexit /b 0\r\n")
            combo = run_cli(["-c", str(path), "compat", "cpd"], bin_dir)
            summary_json = root / "reports" / "summary.json"
            summary_txt = root / "reports" / "summary.txt"
            self.assertEqual(combo, 0)
            self.assertTrue(summary_json.is_file())
            self.assertTrue(summary_txt.is_file())
            single = run_cli(["-c", str(path), "compat"], bin_dir)
            latest = (root / "reports" / "compat.txt").is_file()
        self.assertEqual(single, 0)
        self.assertFalse(summary_json.exists())
        self.assertFalse(summary_txt.exists())
        self.assertTrue(latest)

    def test_fake_tidy_tool_uses_platform_executable_form(self):
        # 假 clang-tidy 必须能在本平台被执行：Windows 的 CreateProcess 不认
        # shebang，POSIX sh 脚本根本跑不起来（win11 全量回归：calls 文件
        # 永远不会写出）。Windows 必须用 .cmd 包装 + Python 转发器，且不能
        # 留下无扩展名脚本让 which 选中不可执行文件。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls, bin_dir = write_tidy_tool(root)
            if os.name == "nt":
                self.assertTrue((bin_dir / "clang-tidy.cmd").is_file())
                self.assertTrue((bin_dir / "clang-tidy-fake.py").is_file())
                self.assertFalse((bin_dir / "clang-tidy").exists())
                # 批处理必须保持 CRLF，且不能被文本模式翻译成 \r\r\n。
                raw = (bin_dir / "clang-tidy.cmd").read_bytes()
                self.assertIn(b"\r\n", raw)
                self.assertNotIn(b"\r\r\n", raw)
            else:
                script = bin_dir / "clang-tidy"
                self.assertTrue(script.is_file())
                self.assertTrue(os.access(str(script), os.X_OK))
                subprocess.run([str(script), "arg1", "arg2"], check=True)
                self.assertIn("arg1 arg2",
                              calls.read_text(encoding="utf-8"))
        self.assertEqual(calls.name, "tidy-calls.txt")

    def test_cli_tidy_mingw_database_is_prepared_on_windows(self):
        # MinGW 兼容数据库（文件系统可观察）与 --extra-arg（clang-tidy 调用契约）。
        with temp_project() as root:
            source = root / "src" / "a.cpp"
            entry = [{
                "directory": str(root),
                "file": str(source),
                "arguments": ["g++", "-c", "-mthreads", "-Wa,-mbig-obj",
                              "-std=gnu++17", str(source)],
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            path = write_text(
                root / "audit.toml",
                TIDY.format(fail_on_warnings="false"))
            calls, bin_dir = write_tidy_tool(root)
            env, clear = fake_tool_env(bin_dir)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "tidy"])
            prepared = (root / "clang-tidy-db"
                        / "compile_commands.json").read_text(encoding="utf-8")
            invoked = calls.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("--extra-arg=--target=x86_64-w64-windows-gnu", invoked)
        self.assertNotIn("-mthreads", prepared)

if __name__ == "__main__":
    unittest.main()
