# -*- coding: utf-8 -*-
"""集成：ASan/UBSan 测试运行流程（CLI + 假构建工具，不启动真实编译）。"""

import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.audit.cli import main
from tests.support.audit.cli_flow import read_summary, run_cli
from tests.support.audit.fakes import fake_tool_env, write_fake_tool
from tests.support.audit.project import write_text
from tests.support.audit.project import temp_project

# 假 cmake：configure 阶段确保构建目录存在，--build 阶段把指定脚本写进
# 构建目录并加执行位。不依赖宿主机的 mkdir/cat（PATH 已被替换）。
CMAKE_TEMPLATE = r'''
build_dir=""
prev=""
for arg in "$@"; do
  if [ "$1" = "--build" ]; then build_dir="$2"; fi
  if [ "$prev" = "-B" ]; then build_dir="$arg"; fi
  prev="$arg"
done
if [ -n "$build_dir" ]; then
  printf '%s\n' '#!/bin/sh' @BODY@ > "$build_dir/@BINARY@"
  /bin/chmod +x "$build_dir/@BINARY@"
fi
exit 0
'''

INTEGRATED = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[test]
framework = "qtest"
executables = ["tst_*"]

[asan]
[ubsan]
[debug]
[tidy]
[compat]
[cpd]
"""

NO_TEST = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[asan]
[ubsan]
[debug]
[tidy]
[compat]
[cpd]
"""

STANDALONE = INTEGRATED + """
[test_project]
source_dir = "tests"
build_system = "cmake"
build_dir = "build/tests"
"""

MISSING_ENTRY = STANDALONE


def _fake_cmake(bin_dir, binary, lines):
    """写一个假 cmake：--build 时在构建目录生成可执行的假测试程序。

    Args:
        bin_dir (Path): 假工具目录。
        binary (str): 生成的可执行文件名。
        lines (list[str]): 假测试程序的脚本体行。
    """
    quoted = " ".join("'" + line + "'" for line in lines)
    body = (CMAKE_TEMPLATE.replace("@BODY@", quoted)
            .replace("@BINARY@", binary))
    write_fake_tool(bin_dir, "cmake", body)


def _bin(root):
    """准备假工具目录并返回 (bin_dir, 是否清空环境)。"""
    bin_dir = Path(root) / "bin"
    bin_dir.mkdir()
    write_fake_tool(bin_dir, "clang++", "exit 0\n")
    return bin_dir


def _run(arguments, bin_dir):
    """静默运行 CLI 并返回退出码。"""
    return run_cli(list(arguments), bin_dir)


class TestTestFlow(unittest.TestCase):
    """测试运行检查的完整 CLI 流程。"""

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_asan_test_pass_writes_report(self):
        with temp_project() as root:
            write_text(root / "audit.toml", INTEGRATED)
            bin_dir = _bin(root)
            _fake_cmake(
                bin_dir, "tst_demo",
                ['echo "ASAN_OPTIONS=$ASAN_OPTIONS"',
                 'echo "QT_QPA_PLATFORM=$QT_QPA_PLATFORM"',
                 'echo "PASS: all tests"',
                 'exit 0'])
            code = _run(["-c", str(root / "audit.toml"), "asan-test"],
                        bin_dir)
            report = (root / "reports" / "test-asan.txt").read_text(
                encoding="utf-8")
            self.assertFalse((root / "reports" / "summary.json").exists())
        self.assertEqual(code, 0)
        self.assertIn("# ASan 测试运行报告", report)
        self.assertIn("命令:", report)
        self.assertIn("cwd:", report)
        self.assertIn("退出码: 0", report)
        self.assertIn("ASAN_OPTIONS=detect_leaks=1", report)
        self.assertIn("QT_QPA_PLATFORM=offscreen", report)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_ubsan_test_failure_returns_1_with_sanitizer_output(self):
        with temp_project() as root:
            write_text(root / "audit.toml", INTEGRATED)
            bin_dir = _bin(root)
            _fake_cmake(
                bin_dir, "tst_demo",
                ['echo "runtime error: signed integer overflow" >&2',
                 'echo "SUMMARY: UndefinedBehaviorSanitizer: undefined-behavior" >&2',
                 'exit 1'])
            code = _run(["-c", str(root / "audit.toml"), "ubsan-test"],
                        bin_dir)
            report = (root / "reports" / "test-ubsan.txt").read_text(
                encoding="utf-8")
        self.assertEqual(code, 1)
        self.assertIn("# UBSan 测试运行报告", report)
        self.assertIn("退出码: 1", report)
        self.assertIn("失败摘要", report)
        self.assertIn("Sanitizer 输出", report)
        self.assertIn("runtime error: signed integer overflow", report)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_asan_without_test_section_skips_and_writes_summary(self):
        with temp_project() as root:
            write_text(root / "audit.toml", NO_TEST)
            bin_dir = _bin(root)
            _fake_cmake(bin_dir, "demo", ["exit 0"])
            code = _run(["-c", str(root / "audit.toml"), "asan", "asan-test"],
                        bin_dir)
            summary = read_summary(root)
            self.assertFalse((root / "reports" / "test-asan.txt").exists())
        self.assertEqual(code, 0)
        names = {entry["name"]: entry for entry in summary["checks"]}
        self.assertTrue(names["asan"]["built"])
        self.assertTrue(names["asan-test"]["skipped"])
        self.assertIn("[test]", names["asan-test"]["skip_reason"])
        self.assertTrue(summary["ok"])

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_standalone_test_project_runs_with_own_entry(self):
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            write_text(root / "audit.toml", STANDALONE)
            bin_dir = _bin(root)
            _fake_cmake(bin_dir, "tst_demo", ["echo PASS", "exit 0"])
            code = _run(["-c", str(root / "audit.toml"), "asan-test"],
                        bin_dir)
            report = (root / "reports" / "test-asan.txt").read_text(
                encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("独立测试工程", report)
        self.assertIn("build/tests/asan", report)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_custom_report_paths_are_used_and_summarized(self):
        body = INTEGRATED.replace(
            'executables = ["tst_*"]',
            'executables = ["tst_*"]\n'
            'report_asan = "logs/asan.txt"\n'
            'report_ubsan = "logs/ubsan.txt"')
        with temp_project() as root:
            write_text(root / "audit.toml", body)
            bin_dir = _bin(root)
            _fake_cmake(bin_dir, "tst_demo", ["echo PASS", "exit 0"])
            code = _run(["-c", str(root / "audit.toml"), "asan-test",
                         "ubsan-test"], bin_dir)
            summary = read_summary(root)
            asan = (root / "logs" / "asan.txt")
            ubsan = (root / "logs" / "ubsan.txt")
            self.assertTrue(asan.is_file())
            self.assertTrue(ubsan.is_file())
            # 默认报告目录不应再出现 test-asan/test-ubsan。
            self.assertFalse((root / "reports" / "test-asan.txt").exists())
            self.assertFalse((root / "reports" / "test-ubsan.txt").exists())
        self.assertEqual(code, 0)
        entries = {entry["name"]: entry for entry in summary["checks"]}
        self.assertEqual(entries["asan-test"]["report"], str(asan))
        self.assertEqual(entries["ubsan-test"]["report"], str(ubsan))

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_build_failure_writes_report_at_configured_path(self):
        body = INTEGRATED.replace(
            'executables = ["tst_*"]',
            'executables = ["tst_*"]\nreport_asan = "logs/asan.txt"')
        with temp_project() as root:
            write_text(root / "audit.toml", body)
            bin_dir = _bin(root)
            write_fake_tool(bin_dir, "cmake", "exit 1\n")
            code = _run(["-c", str(root / "audit.toml"), "asan-test"],
                        bin_dir)
            report = (root / "logs" / "asan.txt").read_text(
                encoding="utf-8")
        self.assertEqual(code, 2)
        self.assertIn("构建失败", report)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_report_path_is_existing_directory_is_config_error(self):
        body = INTEGRATED.replace(
            'executables = ["tst_*"]',
            'executables = ["tst_*"]\nreport_asan = "reports"')
        with temp_project() as root:
            (root / "reports").mkdir()
            write_text(root / "audit.toml", body)
            bin_dir = _bin(root)
            _fake_cmake(bin_dir, "tst_demo", ["exit 0"])
            code = _run(["-c", str(root / "audit.toml"), "--check-config",
                         "asan-test"], bin_dir)
        self.assertEqual(code, 2)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_check_config_missing_test_project_entry_returns_2(self):
        with temp_project() as root:
            write_text(root / "tests" / "README.md", "no entry\n")
            write_text(root / "audit.toml", MISSING_ENTRY)
            bin_dir = _bin(root)
            _fake_cmake(bin_dir, "tst_demo", ["exit 0"])
            code = _run(["-c", str(root / "audit.toml"), "--check-config",
                         "asan-test"], bin_dir)
        self.assertEqual(code, 2)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假工具用 POSIX sh 脚本实现")
    def test_dry_run_reports_test_checks(self):
        with temp_project() as root:
            write_text(root / "audit.toml", INTEGRATED)
            bin_dir = _bin(root)
            _fake_cmake(bin_dir, "tst_demo", ["exit 0"])
            write_fake_tool(bin_dir, "clang-tidy", "exit 0\n")
            env, clear = fake_tool_env(bin_dir)
            out = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=clear), \
                 redirect_stdout(out):
                code = main(["-c", str(root / "audit.toml"), "--dry-run",
                             "asan-test", "ubsan-test"])
            text = out.getvalue()
            self.assertFalse((root / "build").exists())
        self.assertEqual(code, 0)
        self.assertIn("[dry-run] asan-test", text)
        self.assertIn("[dry-run] ubsan-test", text)
        self.assertIn("framework=qtest", text)


if __name__ == "__main__":
    unittest.main()
