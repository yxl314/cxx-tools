# -*- coding: utf-8 -*-
"""ci/preflight 的单元测试。"""

from pathlib import Path
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock


from cxx_tools.ci import config, preflight
from cxx_tools.common import host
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

    def _install_tool(self, directory, name):
        """在 ``directory`` 生成名为 ``name`` 的可执行假工具（跨平台）。

        工具预检只关心"能不能在 PATH 里找到并执行"，不需要真实工具；
        POSIX 用 sh 脚本，Windows 用 .cmd（which 按 PATHEXT 查找）。
        """
        tool_dir = Path(directory)
        tool_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            path = tool_dir / (name + ".cmd")
            path.write_text("@echo off\r\nexit /b 0\r\n",
                            encoding="utf-8", newline="")
            return path
        path = tool_dir / name
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def _merged_env(self, cfg):
        return host.merge_env(dict(os.environ), cfg["env"])

    def test_check_config_missing_tool_raises_config_error(self):
        cfg = self._config("")
        with mock.patch("cxx_tools.common.preflight.which", return_value=None):
            with self.assertRaises(ConfigError):
                preflight.check_config(cfg)

    def test_check_config_finds_tool_in_merged_env_path(self):
        """CI-1：只在 [env] PATH 里存在的工具不能在预检阶段被挡下。"""
        toolbin = self.root / "toolbin"
        self._install_tool(toolbin, "mycmake")
        cfg = self._config(
            '[env]\nPATH = "{0}"\n[tools]\ncmake = "mycmake"\n'
            '[test]\nframework = "none"\n'.format(str(toolbin).replace("\\", "/")))
        preflight.check_config(cfg, env=self._merged_env(cfg))

    def test_check_config_respects_env_path_hiding_tools(self):
        """CI-1：被 [env] PATH 屏蔽的工具必须报错，不能放行到运行期 127。"""
        empty = self.root / "empty-bin"
        empty.mkdir()
        cfg = self._config(
            '[env]\nPATH = "{0}"\n[tools]\ncmake = "cmake"\n'
            '[test]\nframework = "none"\n'.format(str(empty).replace("\\", "/")))
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg, env=self._merged_env(cfg))

    def test_check_config_test_stage_uses_test_env_path(self):
        """CI-1：[test].env 的 PATH 同样参与测试阶段工具预检。"""
        toolbin = self.root / "toolbin"
        self._install_tool(toolbin, "myctest")
        cfg = self._config(
            '[test]\nframework = "ctest"\n'
            '[test.env]\nPATH = "{0}"\n[tools]\nctest = "myctest"\n'
            .format(str(toolbin).replace("\\", "/")))
        env = self._merged_env(cfg)
        preflight.check_config(cfg, env=env)
        empty = self.root / "empty-bin"
        empty.mkdir()
        cfg["test"]["env"]["PATH"] = str(empty)
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg, env=env)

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
        cfg = self._config("")
        cfg["test_project"] = {
            "build_system": "cmake",
            "build_dir": str(self.root / "build-tests")}
        with contextlib.redirect_stdout(io.StringIO()):
            preflight.print_header(cfg)

    def test_print_plan_covers_all_stages(self):
        cfg = self._config('[build]\nmode = "command"\ncommand = ["./x"]\n'
                           '[test]\nframework = "none"\n'
                           '[gate]\ncommands = [["true"]]\n')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            preflight.print_plan(cfg)
        self.assertIn("gate 1/1: true", out.getvalue())
        self.assertIn("build", out.getvalue())
        self.assertIn("test: skipped", out.getvalue())

    def test_print_plan_quotes_hook_arguments(self):
        """CI-4：dry-run 的 hook 行必须按 argv 规则引用，与 gate 行一致。"""
        cfg = self._config('[hooks]\npost = ["/usr/bin/echo", "a b"]\n'
                           '[test]\nframework = "none"\n')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            preflight.print_plan(cfg)
        text = out.getvalue()
        if os.name == "nt":
            self.assertIn('/usr/bin/echo "a b"', text)
        else:
            self.assertIn("/usr/bin/echo 'a b'", text)


    def _build_script(self):
        script = self.root / "build.sh"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        return script

    def test_check_config_allows_test_command_inside_build_dir(self):
        """CI2-6：custom argv 指向构建目录内的构建产物，干净树预检不报错。"""
        self._build_script()
        cfg = self._config(
            '[build]\nmode = "script"\nscript = "build.sh"\n'
            '[test]\nframework = "custom"\n'
            'commands = [["build/ci/example_custom_test", "--verbose"]]\n')
        preflight.check_config(cfg)

    def test_check_config_rejects_missing_test_script_outside_build_dir(self):
        self._build_script()
        cfg = self._config(
            '[build]\nmode = "script"\nscript = "build.sh"\n'
            '[test]\nframework = "custom"\n'
            'commands = [["scripts/run_test.sh"]]\n')
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg)

    def test_check_config_keeps_strict_gate_relative_command(self):
        """CI2-2/CI2-6：gate 在 build 之前执行，相对脚本必须已存在。"""
        cfg = self._config(
            '[build]\nmode = "command"\ncommand = ["true"]\n'
            '[gate]\ncommands = [["scripts/gate.sh"]]\n')
        with self.assertRaises(ConfigError):
            preflight.check_config(cfg)


if __name__ == "__main__":
    unittest.main()
