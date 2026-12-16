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
        self.assertFalse(result.ok)
        self.assertFalse(result.built)
        # 失败时完整输出仍保留在 details（summary.json 也会带上），CLI 回显尾部。
        self.assertEqual(result.summary, "boom")
        self.assertEqual(result.details, "boom")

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
