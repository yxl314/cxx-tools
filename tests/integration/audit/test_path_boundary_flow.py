# -*- coding: utf-8 -*-
"""集成：工具主动写盘路径的项目根边界（bug-hunt NA-1）。

报告 / ``[reports].dir`` / 构建产物 ``output`` 与构建目录一样是"工具主动
写盘"的路径：``--check-config`` 与真实运行都必须拦下越界（``..``、绝对路径、
符号链接穿透）以及覆盖已有源码的配置，且失败时不能留下任何写盘副作用。
"""

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from cxx_tools.audit.cli import main
from tests.support.audit.project import temp_project, write_text
from tests.support.requirements import needs_tool

COMPAT = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[cpd]
[asan]
[debug]

[compat]
rules = ["enum_class"]
report = "{report}"
"""

DEBUG = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[cpd]
[asan]
[compat]

[debug]
output = "{output}"
"""


def _run(root, arguments):
    """静默调用 CLI，返回 (退出码, stderr)。"""
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["-c", str(root / "audit.toml")] + list(arguments))
    return code, err.getvalue(), out.getvalue()


class TestReportPathBoundary(unittest.TestCase):
    """报告路径越界/覆盖源码：check-config 与运行期一致退出 2。"""

    def test_compat_report_parent_escape_is_rejected_without_writing(self):
        with temp_project() as root:
            write_text(root / "audit.toml",
                       COMPAT.format(report="../escape/compat.txt"))
            outside = root.parent / "escape" / "compat.txt"
            code, err, _ = _run(root, ["--check-config", "compat"])
            self.assertEqual(code, 2)
            self.assertIn("config error", err)
            code, err, _ = _run(root, ["compat"])
        self.assertEqual(code, 2)
        self.assertIn("outside project root", err)
        self.assertFalse(outside.exists())

    def test_compat_report_overwriting_source_is_rejected(self):
        with temp_project() as root:
            source = root / "src" / "a.cpp"
            original = source.read_text(encoding="utf-8")
            write_text(root / "audit.toml", COMPAT.format(report="src/a.cpp"))
            code, err, _ = _run(root, ["--check-config", "compat"])
            self.assertEqual(code, 2)
            self.assertIn("must not overwrite", err)
            code, err, _ = _run(root, ["compat"])
            self.assertEqual(code, 2)
            # 源码不能被报告覆盖（破坏性路径的实际证据）。
            self.assertEqual(source.read_text(encoding="utf-8"), original)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_report_dir_symlink_escape_is_rejected(self):
        with temp_project() as root:
            outside = root.parent / "boundary-outside-reports"
            outside.mkdir(exist_ok=True)
            try:
                (root / "reports").symlink_to(outside, target_is_directory=True)
                write_text(root / "audit.toml",
                           COMPAT.format(report="reports/compat.txt"))
                code, err, _ = _run(root, ["--check-config", "compat"])
                self.assertEqual(code, 2)
                self.assertIn("outside project root", err)
                code, err, _ = _run(root, ["compat"])
                self.assertEqual(code, 2)
                self.assertEqual(list(outside.iterdir()), [])
            finally:
                outside.rmdir()

    def test_reports_dir_parent_escape_is_rejected(self):
        with temp_project() as root:
            body = COMPAT.format(report="reports/compat.txt").replace(
                '[project]\nname = "demo"',
                '[reports]\ndir = "../escape-reports"\n\n[project]\nname = "demo"')
            write_text(root / "audit.toml", body)
            code, err, _ = _run(root, ["--check-config", "compat"])
        self.assertEqual(code, 2)
        self.assertIn("outside project root", err)

    def test_in_root_report_path_still_passes(self):
        with temp_project() as root:
            write_text(root / "audit.toml",
                       COMPAT.format(report="reports/deep/compat.txt"))
            code, err, _ = _run(root, ["--check-config", "compat"])
        self.assertEqual(code, 0, err)


class TestOrdinaryFileOverwriteBoundary(unittest.TestCase):
    """报告不得覆盖已有普通文件；只有本工具旧报告允许重跑覆盖（NA-1）。"""

    def _assert_rejected(self, root, report, original):
        write_text(root / "audit.toml", COMPAT.format(report=report))
        target = root / report
        code, err, _ = _run(root, ["--check-config", "compat"])
        self.assertEqual(code, 2, report)
        self.assertIn("must not overwrite", err, report)
        code, err, _ = _run(root, ["compat"])
        self.assertEqual(code, 2, report)
        self.assertIn("must not overwrite", err, report)
        self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_cmakelists_txt_is_not_overwritten(self):
        with temp_project() as root:
            original = (root / "CMakeLists.txt").read_text(encoding="utf-8")
            self._assert_rejected(root, "CMakeLists.txt", original)

    def test_gitignore_is_not_overwritten(self):
        with temp_project() as root:
            write_text(root / ".gitignore", "build/\nreports/\n")
            self._assert_rejected(root, ".gitignore", "build/\nreports/\n")

    def test_makefile_is_not_overwritten(self):
        with temp_project() as root:
            write_text(root / "Makefile", "all:\n\ttrue\n")
            self._assert_rejected(root, "Makefile", "all:\n\ttrue\n")

    def test_readme_markdown_is_not_overwritten(self):
        with temp_project() as root:
            write_text(root / "README.md", "# demo\n")
            self._assert_rejected(root, "README.md", "# demo\n")

    def test_previous_report_rerun_is_allowed(self):
        # 正常重跑不能被误伤：第一次运行写出的 reports/compat.txt 可覆盖。
        with temp_project() as root:
            write_text(root / "audit.toml",
                       COMPAT.format(report="reports/compat.txt"))
            code, err, _ = _run(root, ["compat"])
            self.assertEqual(code, 0, err)
            first = (root / "reports" / "compat.txt").read_text(
                encoding="utf-8")
            self.assertIn("# 兼容性检查", first)
            code, err, _ = _run(root, ["compat"])
            self.assertEqual(code, 0, err)
            self.assertIn("# 兼容性检查",
                          (root / "reports" / "compat.txt").read_text(
                              encoding="utf-8"))

    def test_reports_dir_inside_dedicated_dir_is_rerunnable(self):
        # 专用报告目录中的旧文件即使内容被用户改过也允许重写。
        with temp_project() as root:
            write_text(root / "reports" / "compat.txt", "user edited\n")
            write_text(root / "audit.toml",
                       COMPAT.format(report="reports/compat.txt"))
            code, err, _ = _run(root, ["--check-config", "compat"])
        self.assertEqual(code, 0, err)


class TestSkippedCheckWriteBoundary(unittest.TestCase):
    """被跳过的检查不能成为覆盖项目文件的后门（NA-1 残留绕过）。"""

    def test_skipped_cpd_does_not_overwrite_cmakelists(self):
        from unittest import mock
        with temp_project() as root:
            original = (root / "CMakeLists.txt").read_text(encoding="utf-8")
            body = COMPAT.format(report="reports/compat.txt").replace(
                "[cpd]\n", '[cpd]\nreport = "CMakeLists.txt"\n')
            write_text(root / "audit.toml", body)
            # --check-config 因缺 pmd 跳过 cpd（不校验 cpd 路径），运行期
            # SKIPPED 也不会写报告。
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=None), \
                    mock.patch("cxx_tools.audit.preflight.which",
                               return_value=None):
                code, _err, out = _run(root, ["--check-config", "cpd"])
                self.assertEqual(code, 0, out)
                code, _err, _out = _run(root, ["cpd"])
            self.assertEqual(code, 0)
            self.assertEqual(
                original,
                (root / "CMakeLists.txt").read_text(encoding="utf-8"))


class TestBuildOutputBoundary(unittest.TestCase):
    """构建产物 output 越界/覆盖源码：预检拒绝。"""

    def test_debug_output_parent_escape_is_rejected(self):
        with temp_project() as root:
            write_text(root / "audit.toml",
                       DEBUG.format(output="../escape/debug-bin"))
            code, err, _ = _run(root, ["--check-config", "debug"])
            self.assertEqual(code, 2)
            self.assertIn("outside project root", err)
            code, err, _ = _run(root, ["debug"])
        self.assertEqual(code, 2)
        self.assertFalse((root.parent / "escape" / "debug-bin").exists())

    def test_debug_output_overwriting_source_is_rejected(self):
        with temp_project() as root:
            write_text(root / "audit.toml", DEBUG.format(output="src/a.cpp"))
            code, err, _ = _run(root, ["--check-config", "debug"])
        self.assertEqual(code, 2)
        self.assertIn("must not overwrite", err)

    @needs_tool("cmake")
    def test_in_root_output_still_passes_check_config(self):
        with temp_project() as root:
            write_text(root / "audit.toml",
                       DEBUG.format(output="artifacts/debug-demo"))
            code, err, _ = _run(root, ["--check-config", "debug"])
        self.assertEqual(code, 0, err)


class TestDuplicateWriteTargets(unittest.TestCase):
    """两个检查配同一报告路径：加载配置阶段报配置错误（bug-hunt NA-3）。"""

    def test_duplicate_report_path_is_config_error(self):
        body = COMPAT.format(report="reports/same.txt").replace(
            "[tidy]\n", '[tidy]\nreport = "reports/same.txt"\n')
        with temp_project() as root:
            write_text(root / "audit.toml", body)
            code, err, _ = _run(root, ["--check-config", "compat", "tidy"])
        self.assertEqual(code, 2)
        self.assertIn("config error", err)
        self.assertIn("same path", err)

    @needs_tool("clang-tidy")
    def test_distinct_report_paths_still_pass(self):
        # 该用例校验的是 tidy 报告路径与其它报告不冲突；clang-tidy 是 tidy
        # 的必需工具，缺它的机器（如未安装 clang-tidy 的 mac 环境）无法验证
        # 这一项，按 blocked 记（BLOCKED 标记由 tests/run.py 单独计数）。
        body = COMPAT.format(report="reports/compat.txt").replace(
            "[tidy]\n", '[tidy]\nreport = "reports/clang-tidy.txt"\n')
        with temp_project() as root:
            write_text(root / "audit.toml", body)
            code, err, _ = _run(root, ["--check-config", "compat", "tidy"])
        self.assertEqual(code, 0, err)


if __name__ == "__main__":
    unittest.main()
