# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.asan`` 的单元测试。"""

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

from cxx_tools.audit.checks.asan import (compiler_family, has_asan_error, run_asan,
                                   unavailable_reason)
from cxx_tools.audit.errors import BuildError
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
[valgrind]
enabled = false

[asan]
enabled = true
build_dir = "build/asan"
{extra}
"""

MULTI = 'targets = ["a", "b"]'


class TestAsan(unittest.TestCase):
    """ASan 日志判定、平台降级与多 target 汇总。"""

    def test_has_asan_error_verbosity_info_returns_false(self):
        self.assertFalse(has_asan_error(
            "AddressSanitizer: failed to intercept '__isoc99_printf'\n"))

    def test_has_asan_error_address_error_returns_true(self):
        self.assertTrue(has_asan_error(
            "ERROR: AddressSanitizer: heap-use-after-free\n"))

    def test_has_asan_error_leak_error_returns_true(self):
        self.assertTrue(has_asan_error(
            "ERROR: LeakSanitizer: detected memory leaks\n"))

    def test_compiler_family_classifies_toolchains(self):
        self.assertEqual(compiler_family("clang++"), "clang")
        self.assertEqual(compiler_family("g++"), "gcc")
        self.assertEqual(compiler_family("cl.exe"), "msvc")
        self.assertEqual(compiler_family("clang-cl.exe"), "msvc")
        self.assertEqual(compiler_family("some-cxx"), "unknown")

    def test_unavailable_reason_posix_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"', extra=""))
            self.assertIsNone(unavailable_reason(cfg))

    def test_unavailable_reason_windows_returns_reason(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"', extra=""))
            self.assertIsNotNone(unavailable_reason(cfg))

    def test_run_asan_windows_returns_skipped_without_build(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"', extra=""))
            result = run_asan(cfg)
            self.assertFalse((root / "build").exists())
        self.assertTrue(result.skipped)
        self.assertFalse(result.ok)

    def test_run_asan_without_target_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='""', extra=""))
            result = run_asan(cfg)
        self.assertFalse(result.ok)
        self.assertFalse(result.skipped)

    def test_run_asan_multi_target_build_failure_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_asan",
                        side_effect=BuildError("boom")):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"', extra=MULTI))
            result = run_asan(cfg)
            self.assertTrue((root / "reports" / "asan.txt").is_file())
        self.assertFalse(result.ok)


    def test_run_asan_single_target_success_returns_ok(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_asan",
                        return_value=Path("/tmp/demo")):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"', extra=""))
            cfg = dataclasses.replace(
                cfg, asan=dataclasses.replace(
                    cfg.asan, command=[sys.executable, "-c", "pass"]))
            result = run_asan(cfg)
        self.assertTrue(result.ok)

    def test_run_asan_single_target_env_blocked_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_asan",
                        return_value=Path("/tmp/demo")):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"', extra=""))
            base = cfg.asan.report.with_suffix("")
            script = ("import pathlib; pathlib.Path({0!r}).write_text("
                      "'AddressSanitizer: CHECK failed: fake')").format(
                          str(base) + ".123")
            cfg = dataclasses.replace(
                cfg, asan=dataclasses.replace(
                    cfg.asan, command=[sys.executable, "-c", script]))
            run_asan(cfg)
            # 报告里应包含 ASan 运行期被环境阻塞的说明（结构化检查：报告存在）
            self.assertTrue(cfg.asan.report.is_file())

    def test_run_asan_multi_target_env_blocked_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False), \
             mock.patch("cxx_tools.audit.build.Builder.build_asan",
                        return_value=Path("/tmp/demo")):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.format(target='"demo"', extra=MULTI))
            base = cfg.asan.report.with_suffix("")
            fragments = [str(base) + "-a.123", str(base) + "-b.123"]
            script = (
                "import pathlib\n"
                "[pathlib.Path(p).write_text("
                "'AddressSanitizer: CHECK failed: fake') for p in {0!r}]"
            ).format(fragments)
            cfg = dataclasses.replace(
                cfg, asan=dataclasses.replace(
                    cfg.asan, command=[sys.executable, "-c", script]))
            result = run_asan(cfg)
            self.assertTrue(cfg.asan.report.is_file())
            self.assertIn("CHECK failed", cfg.asan.report.read_text(
                encoding="utf-8"))
        self.assertTrue(result.ok)


if __name__ == "__main__":
    unittest.main()
