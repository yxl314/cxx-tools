# -*- coding: utf-8 -*-
"""ci/preflight 的单元测试。"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock


from cxx_tools.ci import config, preflight
from cxx_tools.common.errors import ConfigError


class TestPreflight(unittest.TestCase):
    """check_config 只对会执行的阶段要求工具存在。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "CMakeLists.txt").write_text("project(test CXX)\n",
                                                  encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _config(self, text):
        path = self.root / "ci.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def test_check_config_missing_tool_raises_config_error(self):
        cfg = self._config("")
        with mock.patch("cxx_tools.common.preflight.which", return_value=None):
            with self.assertRaises(ConfigError):
                preflight.check_config(cfg)

    def test_check_config_skipped_stage_does_not_require_tools(self):
        script = self.root / "build.sh"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        cfg = self._config('[build]\nmode = "command"\ncommand = ["./build.sh"]\n')
        with mock.patch("cxx_tools.common.preflight.which", return_value=None):
            preflight.check_config(cfg)

    def test_check_config_no_tests_does_not_require_ctest(self):
        script = self.root / "build.sh"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        cfg = self._config(
            '[build]\nmode = "command"\ncommand = ["./build.sh"]\n'
            '[test]\nframework = "none"\n')
        with mock.patch("cxx_tools.common.preflight.which", return_value=None):
            preflight.check_config(cfg)

    def test_check_config_output_dir_existing_file_raises(self):
        (self.root / "logs").write_text("not a directory", encoding="utf-8")
        cfg = self._config('[output]\ndir = "logs"\n')
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg)

    def test_check_config_explicit_test_cwd_missing_raises(self):
        cfg = self._config(
            '[test]\nframework = "custom"\ncommands = [["sh", "-c", "true"]]\n'
            'cwd = "missing"\n')
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg)

    def test_check_config_path_build_command_missing_raises(self):
        cfg = self._config(
            '[build]\nmode = "command"\ncommand = ["/no/such/build"]\n')
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg)

    def test_check_config_path_hook_command_missing_raises(self):
        cfg = self._config('[hooks]\npost = ["/no/such/hook"]\n')
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg)

    def test_check_config_hook_command_missing_raises(self):
        cfg = self._config('[hooks]\npost = ["definitely-missing-ci-hook"]\n')
        with mock.patch("cxx_tools.common.preflight.which", return_value=None):
            with self.assertRaises(ConfigError):
                preflight.check_config(cfg)

    def test_check_config_path_gate_command_missing_raises(self):
        cfg = self._config('[gate]\ncommands = [["/no/such/gate"]]\n')
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg)

    def test_check_config_gate_command_missing_raises(self):
        cfg = self._config(
            '[gate]\ncommands = [["definitely-missing-ci-gate"]]\n')
        with mock.patch("cxx_tools.common.preflight.which", return_value=None):
            with self.assertRaises(ConfigError):
                preflight.check_config(cfg)

    def test_print_header_includes_test_project(self):
        import contextlib
        import io
        cfg = self._config("")
        cfg["test_project"] = {
            "build_system": "cmake",
            "build_dir": str(self.root / "build-tests")}
        with contextlib.redirect_stdout(io.StringIO()):
            preflight.print_header(cfg)

    def test_print_plan_covers_all_stages(self):
        import contextlib
        import io
        cfg = self._config('[build]\nmode = "command"\ncommand = ["./x"]\n'
                           '[test]\nframework = "none"\n'
                           '[gate]\ncommands = [["true"]]\n')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            preflight.print_plan(cfg)
        self.assertIn("gate 1/1: true", out.getvalue())
        self.assertIn("build", out.getvalue())
        self.assertIn("test: skipped", out.getvalue())


if __name__ == "__main__":
    unittest.main()
