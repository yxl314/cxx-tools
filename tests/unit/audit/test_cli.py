# -*- coding: utf-8 -*-
"""``cxx_tools.audit.cli`` 的单元测试。"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.audit.errors import BuildError
from cxx_tools.audit.cli import (build_parser, cmd_all, cmd_build, cmd_check,
                           main)
from tests.support.audit.cli_flow import read_summary
from tests.support.audit.project import load_config_text, prepare_project, write_text
from tests.support.audit.project import temp_project

DISABLED = ("[tidy]\nenabled = false\n[cpd]\nenabled = false\n"
            "[asan]\nenabled = false\n[valgrind]\nenabled = false\n"
            "[ubsan]\nenabled = false\n[compat]\nenabled = false\n")

COMPAT_ONLY = ("""
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
[ubsan]
enabled = false

[compat]
rules = ["enum_class"]
""")

BUILD_OK = """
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
[valgrind]
enabled = true
"""

CPD_ONLY = ("""
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
enabled = false
[compat]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
[ubsan]
enabled = false

[cpd]
enabled = true
dirs = ["src"]
report = "reports/cpd.txt"
""")

class TestCli(unittest.TestCase):
    """命令行入口、退出码与子命令分发。"""

    def test_main_valid_config_check_config_returns_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_project(Path(tmp))
            write_text(root / "audit.toml", "[project]\nname = \"demo\"\n"
                                            + DISABLED)
            with redirect_stdout(io.StringIO()):
                code = main(["-c", str(root / "audit.toml"), "--check-config"])
        self.assertEqual(code, 0)

    def test_main_unknown_config_key_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_project(Path(tmp))
            path = write_text(root / "audit.toml",
                              '[project]\nname = "demo"\n[tidy]\ncheck = true\n')
            self.assertEqual(main(["-c", str(path), "--check-config"]), 2)

    def test_main_missing_config_returns_2(self):
        self.assertEqual(
            main(["-c", "/nonexistent/audit.toml", "all"]), 2)

    def test_main_dry_run_with_check_config_raises_system_exit(self):
        with self.assertRaises(SystemExit) as raised:
            main(["--dry-run", "--check-config"])
        self.assertEqual(raised.exception.code, 2)

    def test_main_negative_jobs_raises_system_exit(self):
        with self.assertRaises(SystemExit) as raised:
            main(["--jobs", "-1", "all"])
        self.assertEqual(raised.exception.code, 2)

    def test_main_jobs_zero_is_accepted(self):
        self.assertEqual(
            main(["-c", "/nonexistent/audit.toml", "--jobs", "0", "all"]), 2)

    def test_main_version_exits_zero(self):
        with self.assertRaises(SystemExit) as raised, \
             redirect_stdout(io.StringIO()):
            main(["--version"])
        self.assertEqual(raised.exception.code, 0)

    def test_main_keyboard_interrupt_returns_130(self):
        with mock.patch("cxx_tools.audit.cli.load_config",
                        side_effect=KeyboardInterrupt), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(main(["compat"]), 130)

    def test_cmd_check_failed_compat_returns_1(self):
        with temp_project() as root:
            write_text(root / "src" / "a.cpp",
                       "enum class Color { Red };\n")
            cfg = load_config_text(root, COMPAT_ONLY)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_check(cfg, "compat"), 1)

    def test_cmd_all_all_skipped_returns_2(self):
        with temp_project() as root:
            cfg = load_config_text(root, CPD_ONLY)
            with mock.patch("cxx_tools.audit.checks.cpd.which", return_value=None), \
                 redirect_stdout(io.StringIO()):
                code = cmd_all(cfg)
            summary = read_summary(root)
        self.assertEqual(code, 2)
        self.assertTrue(summary["skipped_all"])

    def test_build_parser_registers_documented_subcommands(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args(["all"]).command, "all")
        self.assertTrue(parser.parse_args(["--check-config"]).check_config)
        self.assertEqual(
            parser.parse_args(["build", "--kind", "debug"]).kind, "debug")
        self.assertEqual(
            parser.parse_args(["build", "--kind", "ubsan"]).kind, "ubsan")

    def test_global_options_may_follow_subcommand(self):
        """-c/--jobs 写在子命令之后也能生效（parent parser 复用声明）。"""
        parser = build_parser()
        before = parser.parse_args(["-c", "x.toml", "--jobs", "2", "all"])
        after = parser.parse_args(["all", "-c", "x.toml", "--jobs", "2"])
        self.assertEqual("x.toml", before.config)
        self.assertEqual("x.toml", after.config)
        self.assertEqual(2, after.jobs)

    def test_main_check_config_all_disabled_returns_0(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", DISABLED)
            with redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "--check-config"])
            self.assertEqual(code, 0)

    def test_cmd_check_build_failure_returns_2(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            with mock.patch("cxx_tools.common.host.is_windows",
                            return_value=False), \
                 mock.patch("cxx_tools.audit.checks.builds.build_variant",
                            side_effect=BuildError("compile failed")), \
                 redirect_stdout(io.StringIO()):
                code = cmd_check(cfg, "asan")
            self.assertEqual(code, 2)

    def test_cmd_check_build_variant_returns_built(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            target = root / "build" / "asan" / "demo"
            with mock.patch("cxx_tools.common.host.is_windows",
                            return_value=False), \
                 mock.patch("cxx_tools.audit.checks.builds.build_variant",
                            return_value=target), \
                 redirect_stdout(io.StringIO()) as out:
                code = cmd_check(cfg, "asan")
            text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("[BUILT] asan", text)
        self.assertFalse((root / "reports" / "asan.txt").exists())

    def test_cmd_build_asan_success_returns_0(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            target = root / "build" / "asan" / "demo"
            with mock.patch("cxx_tools.audit.build.Builder.build_asan",
                            return_value=target), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_build(cfg, "asan"), 0)

    def test_cmd_build_debug_success_returns_0(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            target = root / "build" / "debug" / "demo"
            with mock.patch("cxx_tools.audit.build.Builder.build_debug",
                            return_value=target), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_build(cfg, "debug"), 0)

    def test_cmd_build_ubsan_success_returns_0(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            target = root / "build" / "ubsan" / "demo"
            with mock.patch("cxx_tools.audit.build.Builder.build_ubsan",
                            return_value=target), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_build(cfg, "ubsan"), 0)

    def test_cmd_build_ubsan_failure_returns_2(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            with mock.patch("cxx_tools.audit.build.Builder.build_ubsan",
                            side_effect=BuildError("boom")), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_build(cfg, "ubsan"), 2)

    def test_cmd_build_missing_target_returns_2(self):
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_build(cfg, "asan"), 2)

    def test_cmd_build_failure_returns_2(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            with mock.patch("cxx_tools.audit.build.Builder.build_asan",
                            side_effect=BuildError("boom")), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_build(cfg, "asan"), 2)

    def test_cmd_all_failed_check_returns_1(self):
        with temp_project() as root:
            write_text(root / "src" / "a.cpp",
                       "enum class Color { Red };\n")
            cfg = load_config_text(root, COMPAT_ONLY)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_all(cfg), 1)

    def test_cmd_all_passing_check_returns_0(self):
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_all(cfg), 0)

    def test_main_invalid_toml_returns_2(self):
        # TOML 语法错误由内置解析器抛 TomlError，CLI 统一按配置错误退出 2。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = write_text(root / "audit.toml", "not valid toml = [\n")
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = main(["-c", str(path), "compat"])
        self.assertEqual(code, 2)
        self.assertIn("config error", stderr.getvalue())

if __name__ == "__main__":
    unittest.main()
