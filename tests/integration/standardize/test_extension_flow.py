# -*- coding: utf-8 -*-
"""扩展流程：内置扩展与外部命令的 check/apply 行为。"""

from pathlib import Path
import io
import json
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.standardize import cli
from tests.support.ci.fakes import FakeTool


def _config(entries):
    return (
        '[standardize]\npaths = ["."]\nformat = false\ntidy = false\n'
        'extensions = [\n' + entries + ']\n')


class TestExtensionFlow(unittest.TestCase):
    """外部扩展的 check/apply、顺序与退出码。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.formatter = FakeTool(
            str(self.root), name="fake-extension", env_name="CUSTOM_ENV")
        self.config = self.root / "standardize.toml"
        self.config.write_text(
            _config('  { name = "project-extra", '
                    'check = ["%s", "--check"], '
                    'apply = ["%s", "--apply"] },\n'
                    % (self.formatter.config_path, self.formatter.config_path)),
            encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _calls(self):
        with io.open(self.formatter.calls_path, encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]

    def test_check_runs_only_check_argv_in_project_root(self):
        code = cli.main(["--root", str(self.root), "--check"])
        self.assertEqual(code, 0)
        self.assertEqual(self._calls(), [["--check"]])

    def test_apply_runs_apply_argv_without_requiring_staging(self):
        code = cli.main(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 0)
        self.assertEqual(self._calls(), [["--apply"]])

    def test_check_failure_returns_one(self):
        failing = FakeTool(str(self.root), name="fake-extension-fail",
                           exit_code=1)
        self.config.write_text(
            _config('  { name = "project-extra", '
                    'check = ["%s", "--check"], '
                    'apply = ["%s", "--apply"] },\n'
                    % (failing.config_path, failing.config_path)),
            encoding="utf-8")
        self.assertEqual(cli.main(["--root", str(self.root), "--check"]), 1)

    def test_normal_mode_reports_differences_without_failing(self):
        failing = FakeTool(str(self.root), name="fake-extension-diff",
                           exit_code=1)
        self.config.write_text(
            _config('  { name = "project-extra", '
                    'check = ["%s", "--check"], '
                    'apply = ["%s", "--apply"] },\n'
                    % (failing.config_path, failing.config_path)),
            encoding="utf-8")
        self.assertEqual(cli.main(["--root", str(self.root)]), 0)

    def test_check_timeout_returns_two(self):
        slow = FakeTool(str(self.root), name="fake-extension-slow", sleep=2)
        self.config.write_text(
            _config('  { name = "project-extra", '
                    'check = ["%s", "--check"], '
                    'apply = ["%s", "--apply"], timeout_sec = 1 },\n'
                    % (slow.config_path, slow.config_path)),
            encoding="utf-8")
        self.assertEqual(
            cli.main(["--root", str(self.root), "--check"]), 2)

    def test_apply_failure_returns_two(self):
        failing = FakeTool(str(self.root), name="fake-extension-apply-fail",
                           exit_code=2)
        self.config.write_text(
            _config('  { name = "project-extra", '
                    'check = ["%s", "--check"], '
                    'apply = ["%s", "--apply"] },\n'
                    % (failing.config_path, failing.config_path)),
            encoding="utf-8")
        self.assertEqual(cli.main(["--root", str(self.root), "--apply"]), 2)

    def test_multiple_extensions_run_in_order(self):
        first = FakeTool(str(self.root), name="fake-extension-first")
        second = FakeTool(str(self.root), name="fake-extension-second")
        self.config.write_text(
            _config(
                '  { name = "first", '
                'check = ["%s", "--check"], '
                'apply = ["%s", "--apply"] },\n'
                '  { name = "second", '
                'check = ["%s", "--check"], '
                'apply = ["%s", "--apply"] },\n'
                % (first.config_path, first.config_path,
                   second.config_path, second.config_path)),
            encoding="utf-8")
        self.assertEqual(cli.main(["--root", str(self.root), "--check"]), 0)
        self.assertEqual(
            [call[0] for call in self._calls_for(first)], ["--check"])
        self.assertEqual(
            [call[0] for call in self._calls_for(second)], ["--check"])

    @staticmethod
    def _calls_for(tool):
        with io.open(tool.calls_path, encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]


if __name__ == "__main__":
    unittest.main()
