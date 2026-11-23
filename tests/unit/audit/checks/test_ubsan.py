# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.ubsan`` 的单元测试。"""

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

from cxx_tools.audit.checks.ubsan import (has_ubsan_error, run_ubsan,
                                    unavailable_reason, _ubsan_options)
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.process import CommandResult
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
enabled = false

[ubsan]
enabled = true
build_dir = "build/ubsan"
"""

MULTI = 'targets = ["a", "b"]\ntarget_args = { b = ["fail"] }'


class TestUbsan(unittest.TestCase):
    """UBSan 日志判定、平台降级与多 target 汇总。"""

    def test_has_ubsan_error_clean_log_returns_false(self):
        self.assertFalse(has_ubsan_error("all good\n"))

    def test_has_ubsan_error_runtime_error_returns_true(self):
        self.assertTrue(has_ubsan_error(
            "a.cpp:4:9: runtime error: signed integer overflow\n"))

    def test_has_ubsan_error_summary_returns_true(self):
        self.assertTrue(has_ubsan_error(
            "SUMMARY: UndefinedBehaviorSanitizer: undefined-behavior a.cpp\n"))

    def test_ubsan_options_defaults_and_override(self):
        value = _ubsan_options({"halt_on_error": "0", "print_stacktrace": "0"})
        self.assertIn("halt_on_error=0", value)
        self.assertIn("print_stacktrace=0", value)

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

    def test_run_ubsan_windows_returns_skipped_without_build(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            result = run_ubsan(cfg)
            self.assertFalse((root / "build").exists())
        self.assertTrue(result.skipped)
        self.assertFalse(result.ok)

    def test_run_ubsan_without_target_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='""'))
            result = run_ubsan(cfg)
        self.assertFalse(result.ok)
        self.assertFalse(result.skipped)

    def test_run_ubsan_single_target_success_returns_ok(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_ubsan",
                        return_value=Path("/tmp/demo")):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            cfg = dataclasses.replace(
                cfg, ubsan=dataclasses.replace(
                    cfg.ubsan, command=[sys.executable, "-c", "pass"]))
            result = run_ubsan(cfg)
            self.assertTrue(cfg.ubsan.report.is_file())
        self.assertTrue(result.ok)

    def test_run_ubsan_runtime_error_returns_failure(self):
        script = (
            "import sys\n"
            "sys.stderr.write('runtime error: signed integer overflow\\n')\n")
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_ubsan",
                        return_value=Path("/tmp/demo")):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            cfg = dataclasses.replace(
                cfg, ubsan=dataclasses.replace(
                    cfg.ubsan, command=[sys.executable, "-c", script]))
            result = run_ubsan(cfg)
            report = cfg.ubsan.report.read_text(encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("signed integer overflow", report)

    def test_run_ubsan_build_error_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_ubsan",
                        side_effect=BuildError("boom")):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE.format(target='"demo"'))
            result = run_ubsan(cfg)
        self.assertFalse(result.ok)

    def test_run_ubsan_multi_target_reports_failures(self):
        def fake_run_program(cfg, spec, command, env, report,
                             hooks_enabled=True):
            """替身：按命令里的 fail 参数写 stderr 日志。"""
            log = report.with_name(report.stem + "-stderr.log")
            log.parent.mkdir(parents=True, exist_ok=True)
            if "fail" in command:
                log.write_text("runtime error: fake\n", encoding="utf-8")
            else:
                log.write_text("clean\n", encoding="utf-8")
            return CommandResult(command, 0, "", "", 0.0)

        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_ubsan",
                        return_value=Path("/tmp/demo")), \
             mock.patch("cxx_tools.audit.checks.ubsan.run_program",
                        side_effect=fake_run_program):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"') + MULTI)
            result = run_ubsan(cfg)
            self.assertTrue(cfg.ubsan.report.is_file())
            text = cfg.ubsan.report.read_text(encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertIn("b", text)


if __name__ == "__main__":
    unittest.main()
