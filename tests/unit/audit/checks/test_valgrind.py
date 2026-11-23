# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.valgrind`` 的单元测试。"""

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.errors import BuildError
from cxx_tools.common.process import CommandResult
from cxx_tools.audit.checks.valgrind import (has_valgrind_error, run_valgrind,
                                       unavailable_reason)
from tests.support.audit.project import load_config_text, prepare_project

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = {target}

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false

[valgrind]
enabled = true
build_dir = "build/debug"
"""


class TestValgrind(unittest.TestCase):
    """Valgrind 日志判定与缺件/平台降级。"""

    def test_has_valgrind_error_clean_summary_returns_false(self):
        self.assertFalse(has_valgrind_error(
            "ERROR SUMMARY: 0 errors from 0 contexts\n"))

    def test_has_valgrind_error_errors_returns_true(self):
        self.assertTrue(has_valgrind_error(
            "ERROR SUMMARY: 3 errors from 1 contexts\n"))

    def test_has_valgrind_error_definitely_lost_returns_true(self):
        self.assertTrue(has_valgrind_error(
            "definitely lost: 8 bytes in 1 blocks\n"))

    def test_unavailable_reason_posix_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            self.assertIsNone(unavailable_reason(cfg))

    def test_unavailable_reason_windows_returns_reason(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            self.assertIsNotNone(unavailable_reason(cfg))

    def test_run_valgrind_windows_returns_skipped_without_build(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            result = run_valgrind(cfg)
            self.assertFalse((root / "build").exists())
        self.assertTrue(result.skipped)

    def test_run_valgrind_missing_tool_returns_skipped_without_build(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            with mock.patch("cxx_tools.audit.checks.valgrind.which",
                            return_value=None):
                result = run_valgrind(cfg)
            self.assertFalse((root / "build").exists())
        self.assertTrue(result.skipped)

    def test_run_valgrind_without_target_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='""'))
            result = run_valgrind(cfg)
        self.assertFalse(result.ok)
        self.assertFalse(result.skipped)


    @staticmethod
    def _fake_run_program(cfg, spec, command, env, report,
                          hooks_enabled=True):
        """替身：写 valgrind 日志并按命令里的 fail 参数返回不同结论。"""
        log = report.with_suffix(".valgrind.log")
        log.parent.mkdir(parents=True, exist_ok=True)
        if "fail" in command:
            log.write_text("ERROR SUMMARY: 3 errors from 1 contexts")
        else:
            log.write_text("ERROR SUMMARY: 0 errors from 0 contexts")
        return CommandResult(command, 0, "", "", 0.0)

    def test_run_valgrind_single_target_success_returns_ok(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_debug",
                        return_value=Path("/tmp/demo")), \
             mock.patch("cxx_tools.audit.checks.valgrind.which",
                        return_value="/fake/valgrind"), \
             mock.patch("cxx_tools.audit.checks.valgrind.run_program",
                        side_effect=self._fake_run_program):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            cfg = dataclasses.replace(
                cfg, valgrind=dataclasses.replace(
                    cfg.valgrind, command=[sys.executable, "-c", "pass"]))
            result = run_valgrind(cfg)
        self.assertTrue(result.ok)

    def test_run_valgrind_single_target_missing_command_returns_skipped(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_debug",
                        return_value=Path("/tmp/demo")), \
             mock.patch("cxx_tools.audit.checks.valgrind.which",
                        return_value="/fake/valgrind"), \
             mock.patch("cxx_tools.audit.checks.valgrind.run_program",
                        return_value=CommandResult(["x"], 127, "", "", 0.0)):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            cfg = dataclasses.replace(
                cfg, valgrind=dataclasses.replace(
                    cfg.valgrind, command=["no-such-command-audit-xyz"]))
            result = run_valgrind(cfg)
        self.assertTrue(result.skipped)

    def test_run_valgrind_build_error_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_debug",
                        side_effect=BuildError("boom")), \
             mock.patch("cxx_tools.audit.checks.valgrind.which",
                        return_value="/fake/valgrind"):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            result = run_valgrind(cfg)
        self.assertFalse(result.ok)

    def test_run_valgrind_multi_target_reports_failures(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_debug",
                        return_value=Path("/tmp/demo")), \
             mock.patch("cxx_tools.audit.checks.valgrind.which",
                        return_value="/fake/valgrind"), \
             mock.patch("cxx_tools.audit.checks.valgrind.run_program",
                        side_effect=self._fake_run_program):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            cfg = dataclasses.replace(
                cfg, valgrind=dataclasses.replace(
                    cfg.valgrind, command=[sys.executable, "-c", "pass"],
                    targets=["a", "b"], target_args={"b": ["fail"]}))
            result = run_valgrind(cfg)
            self.assertTrue(cfg.valgrind.report.is_file())
        self.assertFalse(result.ok)


if __name__ == "__main__":
    unittest.main()
