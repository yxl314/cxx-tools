# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.builds`` 的单元测试。"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.audit.checks.builds import (run_build_check,
                                           unsupported_reason)
from cxx_tools.audit.errors import BuildError
from tests.support.audit.project import load_config_text, prepare_project

BASE = """
[project]
name = "demo"
root = "."
target = "demo"
[tidy]
[compat]
[cpd]
[asan]
[ubsan]
[debug]
"""


class TestBuilds(unittest.TestCase):
    """三种构建变体只构建、不运行。"""

    def test_run_build_check_returns_built_on_success(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            artifact = root / "build" / "asan" / "demo"
            with mock.patch(
                    "cxx_tools.audit.build.Builder.run_build",
                    return_value=artifact):
                result = run_build_check(cfg, "asan")
        self.assertTrue(result.ok)
        self.assertTrue(result.built)
        self.assertFalse(result.skipped)
        self.assertEqual(result.report, artifact)
        self.assertIn("构建成功", result.summary)

    def test_run_build_check_failure_is_fail(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            with mock.patch(
                    "cxx_tools.audit.build.Builder.run_build",
                    side_effect=BuildError("boom")):
                result = run_build_check(cfg, "ubsan")
            report = cfg.reports.dir / "build-ubsan.txt"
            # 失败时写报告并指向它（详见报告），不再只留一行摘要。
            self.assertEqual(report, result.report)
            self.assertTrue(report.is_file())
            self.assertIn("boom", report.read_text(encoding="utf-8"))
        self.assertFalse(result.ok)
        self.assertFalse(result.built)
        self.assertEqual(result.summary, "boom（详见报告）")

    def test_build_failure_report_contains_full_compiler_output(self):
        """构建失败时完整输出（含编译器错误）进入报告文件与 details。

        CLI 只打印 summary 与报告路径；此前 details 里有完整输出但没有报告
        文件，用户只看到"构建失败"而看不到真正的编译错误。
        """
        output = "\n".join(
            ["main.cpp:{0}: error: boom{0}".format(index)
             for index in range(1, 41)]
            + ["make: *** [Makefile:12: all] Error 1"])
        message = "构建（asan）失败：\n" + output
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            with mock.patch(
                    "cxx_tools.audit.build.Builder.run_build",
                    side_effect=BuildError(message)):
                result = run_build_check(cfg, "asan")
            report = cfg.reports.dir / "build-asan.txt"
            self.assertEqual(report, result.report)
            self.assertTrue(report.is_file())
            text = report.read_text(encoding="utf-8")
            self.assertIn("main.cpp:1: error: boom1", text)
            self.assertIn("main.cpp:40: error: boom40", text)
            self.assertIn("make: *** [Makefile:12: all] Error 1", text)
        self.assertIn("详见报告", result.summary)
        self.assertTrue(result.build_error)
        self.assertEqual(message, result.details)

    def test_windows_asan_is_skipped_without_build(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            result = run_build_check(cfg, "asan")
        self.assertTrue(result.skipped)
        self.assertFalse(result.ok)

    def test_windows_debug_build_is_not_skipped(self):
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True):
            self.assertIsNone(unsupported_reason("debug"))


if __name__ == "__main__":
    unittest.main()
