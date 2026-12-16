# -*- coding: utf-8 -*-
"""``cxx_tools.audit.cli`` 的单元测试。"""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.audit.errors import BuildError
from cxx_tools.audit.cli import _print_entries, build_parser, cmd_checks, main
from cxx_tools.audit.registry import CheckSpec
from cxx_tools.audit.types import CheckResult
from tests.support.audit.cli_flow import read_summary
from tests.support.audit.project import load_config_text, prepare_project, write_text
from tests.support.audit.project import temp_project

COMPAT_ONLY = ("""
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[cpd]
[asan]
[debug]
[ubsan]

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
[compat]
[cpd]
[asan]
[debug]
"""

CPD_ONLY = ("""
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[compat]
[asan]
[debug]
[ubsan]

[cpd]
dirs = ["src"]
report = "reports/cpd.txt"
""")

MINIMAL = """
[project]
name = "demo"
root = "."
build_system = "cmake"
"""



class TestPrintBuildFailureDetails(unittest.TestCase):
    """构建失败的完整输出要回显到终端（否则用户只看到一行摘要）。"""

    def test_print_entries_shows_build_details_tail(self):
        details = "\n".join("line{0}".format(index) for index in range(30))
        entries = [CheckResult(name="debug", report=Path("build"), ok=False,
                               summary="boom", details=details,
                               build_error=True)]
        out = io.StringIO()
        with redirect_stdout(out):
            _print_entries(entries)
        text = out.getvalue()
        self.assertIn("[FAIL] debug: boom", text)
        # 只回显最后 20 行：line29 在、line0 不在。
        self.assertIn("line29", text)
        self.assertIn("line10", text)
        self.assertNotIn("line9\n", text)

    def test_print_entries_skips_details_for_non_build_checks(self):
        entries = [CheckResult(name="compat", report=Path("r.txt"), ok=False,
                               summary="boom", details="extra output")]
        out = io.StringIO()
        with redirect_stdout(out):
            _print_entries(entries)
        self.assertNotIn("extra output", out.getvalue())

class TestCli(unittest.TestCase):
    """命令行入口、退出码与多检查分发。"""

    def test_main_valid_config_check_config_returns_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_project(Path(tmp))
            write_text(root / "audit.toml", MINIMAL)
            with redirect_stdout(io.StringIO()):
                code = main(["-c", str(root / "audit.toml"),
                             "--check-config", "compat"])
        self.assertEqual(code, 0)

    def test_main_check_config_without_names_validates_everything(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", MINIMAL)
            with mock.patch("cxx_tools.audit.cli.check_config") as check:
                code = main(["-c", str(path), "--check-config"])
        self.assertEqual(code, 0)
        check.assert_called_once()
        self.assertIsNone(check.call_args.args[1])

    def test_main_check_config_with_names_passes_subset(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", MINIMAL)
            with mock.patch("cxx_tools.audit.cli.check_config") as check:
                code = main(["-c", str(path), "--check-config", "tidy", "cpd"])
        self.assertEqual(code, 0)
        self.assertEqual(check.call_args.args[1], ["tidy", "cpd"])

    def test_main_check_config_rejects_all(self):
        with self.assertRaises(SystemExit) as raised, \
             redirect_stderr(io.StringIO()):
            main(["--check-config", "all"])
        self.assertEqual(raised.exception.code, 2)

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

    def test_main_dry_run_without_checks_raises_system_exit(self):
        with self.assertRaises(SystemExit) as raised, \
             redirect_stderr(io.StringIO()):
            main(["--dry-run"])
        self.assertEqual(raised.exception.code, 2)

    def test_main_without_checks_raises_system_exit(self):
        with self.assertRaises(SystemExit) as raised, \
             redirect_stderr(io.StringIO()):
            main([])
        self.assertEqual(raised.exception.code, 2)

    def test_main_rejects_all_combined_with_individual_check(self):
        with self.assertRaises(SystemExit) as raised, \
             redirect_stderr(io.StringIO()):
            main(["all", "tidy"])
        self.assertEqual(raised.exception.code, 2)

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

    def test_cmd_checks_failed_compat_returns_1(self):
        with temp_project() as root:
            write_text(root / "src" / "a.cpp",
                       "enum class Color { Red };\n")
            cfg = load_config_text(root, COMPAT_ONLY)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_checks(cfg, ["compat"]), 1)

    def test_cmd_checks_single_skipped_returns_0(self):
        with temp_project() as root:
            cfg = load_config_text(root, CPD_ONLY)
            with mock.patch("cxx_tools.audit.checks.cpd.which", return_value=None), \
                 redirect_stdout(io.StringIO()):
                code = cmd_checks(cfg, ["cpd"])
        self.assertEqual(code, 0)

    def test_cmd_checks_combination_writes_summary(self):
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY)
            with mock.patch("cxx_tools.audit.checks.cpd.which", return_value=None), \
                 redirect_stdout(io.StringIO()):
                code = cmd_checks(cfg, ["compat", "cpd"])
            summary = read_summary(root)
        self.assertEqual(code, 0)
        self.assertEqual([item["name"] for item in summary["checks"]],
                         ["compat", "cpd"])
        self.assertFalse(summary["skipped_all"])

    def test_cmd_checks_combination_all_skipped_returns_2(self):
        def skipped(name):
            return CheckSpec(
                name=name,
                run=lambda cfg: CheckResult(
                    name=name, report=Path("unused"), ok=False,
                    summary="skipped", skipped=True, skip_reason="no tool"),
                tools=lambda cfg: [],
                describe=lambda cfg: name)

        with temp_project() as root:
            cfg = load_config_text(root, MINIMAL)
            with mock.patch("cxx_tools.audit.registry.CHECKS",
                            (skipped("a"), skipped("b"))), \
                 redirect_stdout(io.StringIO()):
                code = cmd_checks(cfg, ["a", "b"])
            summary = read_summary(root)
        self.assertEqual(code, 2)
        self.assertTrue(summary["skipped_all"])

    def test_main_all_runs_every_registered_spec(self):
        calls = []

        def fake_run(cfg):
            calls.append("compat")
            return CheckResult(
                name="compat", report=Path("unused"), ok=True, summary="ok")

        spec = CheckSpec(
            name="compat", run=fake_run, tools=lambda cfg: [],
            describe=lambda cfg: "compat")
        with temp_project() as root:
            path = write_text(root / "audit.toml", COMPAT_ONLY)
            with mock.patch("cxx_tools.audit.registry.CHECKS", (spec,)), \
                 mock.patch("cxx_tools.audit.cli.check_config"), \
                 redirect_stdout(io.StringIO()):
                code = main(["-c", str(path), "all"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["compat"])

    def test_build_parser_accepts_one_or_more_checks(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args(["all"]).checks, ["all"])
        self.assertEqual(parser.parse_args(["tidy", "cpd"]).checks,
                         ["tidy", "cpd"])
        self.assertTrue(parser.parse_args(["--check-config"]).check_config)
        with self.assertRaises(SystemExit):
            parser.parse_args(["build", "--kind", "debug"])

    def test_global_config_may_follow_checks(self):
        parser = build_parser()
        before = parser.parse_args(["-c", "x.toml", "all"])
        after = parser.parse_args(["all", "-c", "x.toml"])
        self.assertEqual("x.toml", before.config)
        self.assertEqual("x.toml", after.config)

    def test_main_check_config_without_checks_checks_all(self):
        with temp_project() as root:
            path = write_text(root / "audit.toml", MINIMAL)
            with mock.patch("cxx_tools.audit.cli.check_config"):
                with redirect_stdout(io.StringIO()):
                    code = main(["-c", str(path), "--check-config"])
        self.assertEqual(code, 0)

    def test_cmd_checks_build_failure_returns_2(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            with mock.patch("cxx_tools.common.host.is_windows",
                            return_value=False), \
                 mock.patch("cxx_tools.audit.build.Builder.run_build",
                            side_effect=BuildError("compile failed")), \
                 redirect_stdout(io.StringIO()):
                code = cmd_checks(cfg, ["asan"])
            self.assertEqual(code, 2)

    def test_cmd_checks_build_variant_returns_built(self):
        with temp_project() as root:
            cfg = load_config_text(root, BUILD_OK)
            target = root / "build" / "asan" / "demo"
            with mock.patch("cxx_tools.common.host.is_windows",
                            return_value=False), \
                 mock.patch("cxx_tools.audit.build.Builder.run_build",
                            return_value=target), \
                 redirect_stdout(io.StringIO()) as out:
                code = cmd_checks(cfg, ["asan"])
            text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("[BUILT] asan", text)
        self.assertFalse((root / "reports" / "asan.txt").exists())

    def test_cmd_checks_single_run_invalidates_stale_summary(self):
        # 先组合运行写 summary（伪造 8 项历史上限），再单项运行：旧 summary
        # 必须被删除，CI 不能读到上一次的判定（bug-hunt NA-4）。
        from cxx_tools.audit.report import (summary_paths,
                                            write_summary,
                                            write_text_summary)
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY)
            historical = [
                CheckResult(name=name, report=Path("unused"), ok=False,
                            summary="old failure")
                for name in ("compat", "tidy", "cpd", "asan", "debug")]
            write_summary(cfg.reports.dir, historical)
            write_text_summary(cfg.reports.dir, historical)
            json_path, txt_path = summary_paths(cfg.reports.dir)
            self.assertTrue(json_path.is_file())
            out = io.StringIO()
            with redirect_stdout(out):
                code = cmd_checks(cfg, ["compat"])
            text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertFalse(json_path.exists())
        self.assertFalse(txt_path.exists())
        self.assertIn("removed stale", text)

    def test_cmd_checks_single_run_without_stale_summary_is_noop(self):
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY)
            out = io.StringIO()
            with redirect_stdout(out):
                code = cmd_checks(cfg, ["compat"])
            text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertNotIn("removed stale", text)

    def test_cmd_checks_combination_still_writes_summary(self):
        with temp_project() as root:
            cfg = load_config_text(root, CPD_ONLY)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=None), \
                 redirect_stdout(io.StringIO()):
                code = cmd_checks(cfg, ["compat", "cpd"])
            summary = read_summary(root)
        self.assertEqual(code, 0)
        self.assertEqual(len(summary["checks"]), 2)

    def test_cmd_checks_combination_failed_check_returns_1(self):
        with temp_project() as root:
            write_text(root / "src" / "a.cpp",
                       "enum class Color { Red };\n")
            cfg = load_config_text(root, COMPAT_ONLY)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_checks(cfg, ["compat", "cpd"]), 1)

    def test_cmd_checks_combination_passing_checks_returns_0(self):
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY)
            with mock.patch("cxx_tools.audit.checks.cpd.which", return_value=None), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(cmd_checks(cfg, ["compat", "cpd"]), 0)

    def test_main_invalid_toml_returns_2(self):
        # TOML 语法错误由 tomllib 抛 TOMLDecodeError，common.config 统一包成
        # ConfigError，CLI 按配置错误退出 2。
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
