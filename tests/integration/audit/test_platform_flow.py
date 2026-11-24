# -*- coding: utf-8 -*-
"""集成：平台降级流程（Windows 上不支持项走 SKIPPED/配置错误）。"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.audit.cli import main
from tests.support.audit.cli_flow import read_summary
from tests.support.audit.project import prepare_project, write_text
from tests.support.audit.project import temp_project

BODY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = true
build_dir = "build/asan"

[ubsan]
enabled = true
build_dir = "build/ubsan"

[valgrind]
enabled = false
build_dir = "build/debug"
"""

class TestPlatformFlow(unittest.TestCase):
    """平台不支持的检查在 CLI 层的降级行为。"""

    def test_windows_all_with_only_unsupported_checks_returns_2(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", BODY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "all"])
            summary = read_summary(root)
            self.assertFalse((root / "build").exists())
        self.assertEqual(code, 2)
        self.assertTrue(summary["skipped_all"])

    def test_windows_build_asan_returns_config_error(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", BODY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(["-c", str(path), "build", "--kind", "asan"]), 2)

    def test_windows_build_ubsan_returns_config_error(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", BODY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(["-c", str(path), "build", "--kind", "ubsan"]), 2)

    def test_windows_dry_run_returns_0(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", BODY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(["-c", str(path), "--dry-run", "all"]), 0)

if __name__ == "__main__":
    unittest.main()
