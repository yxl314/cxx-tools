# -*- coding: utf-8 -*-
"""ci/cli 的单元测试。"""

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest


from cxx_tools.ci import cli


class TestCli(unittest.TestCase):
    """命令行入口的解析与 dry-run 行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = self.root / "ci.toml"
        self.config.write_text(
            '[build]\nmode = "command"\ncommand = ["./build.sh"]\n'
            '[test]\nframework = "none"\n', encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_main_dry_run_returns_zero_without_side_effects(self):
        code = cli.main(["-c", str(self.config), "--dry-run"])
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "build").exists())

    def test_main_missing_config_returns_config_error(self):
        code = cli.main(["-c", str(self.root / "missing.toml")])
        self.assertEqual(code, 2)

    def test_config_error_is_written_to_stderr(self):
        """错误信息只写 stderr：脚本按 stderr 判失败不会漏。"""
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli.main(["-c", str(self.root / "missing.toml")])
        self.assertEqual(code, 2)
        self.assertIn("[cxx-ci] error:", err.getvalue())
        self.assertNotIn("error:", out.getvalue())

    def test_invalid_common_config_exits_two_with_prefix(self):
        """同目录公共配置非法时按配置错误退出 2，错误带工具前缀。"""
        (self.root / "cxx_tools.toml").write_text(
            'unknown_key = 1\n', encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["-c", str(self.config)])
        self.assertEqual(code, 2)
        self.assertIn("[cxx-ci] error:", err.getvalue())
        self.assertIn("unknown_key", err.getvalue())

    def test_custom_build_with_project_file_exits_two(self):
        """custom 模式下写 project_file 是配置错误：退出码 2 且写 stderr。"""
        bad = self.root / "bad.toml"
        bad.write_text(
            'project_file = "CMakeLists.txt"\n'
            '[build]\nmode = "command"\ncommand = ["./build.sh"]\n',
            encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["-c", str(bad)])
        self.assertEqual(code, 2)
        self.assertIn("[cxx-ci] error:", err.getvalue())
        self.assertIn("project_file", err.getvalue())

    def test_main_negative_jobs_is_usage_error(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["-c", str(self.config), "--jobs", "-1"])
        self.assertEqual(caught.exception.code, 2)

    def test_main_check_config_and_dry_run_conflict(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["-c", str(self.config), "--check-config", "--dry-run"])
        self.assertEqual(caught.exception.code, 2)

    def test_main_rejects_positional_config(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main([str(self.config)])
        self.assertEqual(caught.exception.code, 2)

    def test_main_check_config_returns_zero(self):
        self.assertEqual(
            cli.main(["-c", str(self.config), "--check-config"]), 0)

    def test_main_executes_pipeline_successfully(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="fake-build",
                        create_file=str(self.root / "built.txt"))
        config = self.root / "run.toml"
        config.write_text(
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(tool.config_path),
            encoding="utf-8")
        self.assertEqual(cli.main(["-c", str(config)]), 0)
        self.assertTrue((self.root / "built.txt").is_file())

    def test_main_build_failure_returns_one(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="fake-build", exit_code=1)
        config = self.root / "fail.toml"
        config.write_text(
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(tool.config_path),
            encoding="utf-8")
        self.assertEqual(cli.main(["-c", str(config)]), 1)

    def test_main_stage_error_returns_one(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="fake-build")
        config = self.root / "stage-error.toml"
        config.write_text(
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "gtest"\n'
            'executables = ["build/missing_*"]\n'.format(tool.config_path),
            encoding="utf-8")
        self.assertEqual(cli.main(["-c", str(config)]), 1)

    def test_main_skips_unselected_stages(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="fake-build")
        config = self.root / "steps.toml"
        config.write_text(
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(tool.config_path),
            encoding="utf-8")
        self.assertEqual(
            cli.main(["-c", str(config), "--steps", "build"]), 0)

    def test_main_jobs_zero_uses_default(self):
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="fake-build")
        config = self.root / "jobs.toml"
        config.write_text(
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(tool.config_path),
            encoding="utf-8")
        self.assertEqual(cli.main(["-c", str(config), "--jobs", "0"]), 0)

    def test_main_delegates_and_returns_exit_code(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--help"])
        self.assertEqual(caught.exception.code, 0)

    def test_main_keyboard_interrupt_returns_130(self):
        from unittest import mock
        with mock.patch.object(cli, "_run", side_effect=KeyboardInterrupt):
            self.assertEqual(cli.main([]), 130)


if __name__ == "__main__":
    unittest.main()
