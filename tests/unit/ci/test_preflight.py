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
        """CI-1：只在 [env] PATH 里存在的工具不能在预检阶段被挡下。

        ``[env] PATH`` 只含假工具目录时，默认 make 探测会退到 ``nmake``，
        从而触发 NMake/VS 开发环境预检（CI3-4）；本用例只关心 CMake 工具
        的 PATH 解析，因此显式配置 make 为同一目录里的假工具，避免被
        NMake 预检拦截。
        """
        toolbin = self.root / "toolbin"
        self._install_tool(toolbin, "mycmake")
        self._install_tool(toolbin, "mymake")
        cfg = self._config(
            '[env]\nPATH = "{0}"\n[tools]\ncmake = "mycmake"\n'
            'make = "mymake"\n[test]\nframework = "none"\n'.format(
                str(toolbin).replace("\\", "/")))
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


class TestNMakeEnvironment(unittest.TestCase):
    """CI3-4：NMake 生成器下预检 nmake/cl，缺失时报可操作的 vcvars 错误。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _cfg(self, make="make", configure_args=None, mode="auto", env=None):
        return {
            "root": str(self.root),
            "build_system": "cmake",
            "build": str(self.root / "build" / "ci"),
            "configure_args": list(configure_args or []),
            "build_config": {"mode": mode},
            "tools": {"make": make},
            "env": dict(env or {}),
        }

    def _check(self, cfg, found):
        """在 Windows 平台上调用预检，``found`` 决定 which 结果。"""
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        calls = []

        def fake_which(name, path=None):
            calls.append((name, path))
            return found(name)

        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", side_effect=fake_which):
            preflight._check_nmake_environment(
                cfg, preflight._search_path(cfg["env"]) and cfg["env"])
        return calls

    def test_nmake_generator_missing_tools_is_config_error(self):
        cfg = self._cfg(configure_args=["-G", "NMake Makefiles"])
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", return_value=None):
            with self.assertRaises(ConfigError) as caught:
                preflight._check_nmake_environment(cfg, None)
        message = str(caught.exception)
        self.assertIn("vcvars", message)
        self.assertIn("nmake", message)
        self.assertIn("cl", message)
        self.assertIn("PATH", message)

    def test_tools_make_nmake_triggers_without_generator_flag(self):
        cfg = self._cfg(make="nmake")
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", return_value=None):
            with self.assertRaises(ConfigError) as caught:
                preflight._check_nmake_environment(cfg, None)
        self.assertIn("vcvars", str(caught.exception))

    def test_tools_make_nmake_absolute_path_triggers(self):
        cfg = self._cfg(make="C:\\Program Files\\Microsoft Visual Studio\\nmake.exe")
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", return_value=None):
            with self.assertRaises(ConfigError):
                preflight._check_nmake_environment(cfg, None)

    def test_non_windows_does_not_check_nmake(self):
        cfg = self._cfg(make="nmake")
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, False), mock.patch(
                "cxx_tools.ci.preflight.which", return_value=None) as which:
            preflight._check_nmake_environment(cfg, None)
        which.assert_not_called()

    def test_non_nmake_generator_does_not_check(self):
        cfg = self._cfg(configure_args=["-G", "Ninja"])
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", return_value=None) as which:
            preflight._check_nmake_environment(cfg, None)
        which.assert_not_called()

    def test_custom_build_mode_does_not_check(self):
        cfg = self._cfg(make="nmake", mode="command")
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", return_value=None) as which:
            preflight._check_nmake_environment(cfg, None)
        which.assert_not_called()

    def test_complete_msvc_env_path_passes_and_is_used(self):
        cfg = self._cfg(configure_args=["-G", "NMake Makefiles"],
                        env={"PATH": "C:/VS/bin"})
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        calls = []

        def fake_which(name, path=None):
            calls.append((name, path))
            return "C:/VS/bin/{0}.exe".format(name)

        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", side_effect=fake_which):
            preflight._check_nmake_environment(cfg, {"PATH": "C:/VS/bin"})
        self.assertEqual(["nmake", "cl"], [name for name, _path in calls])
        self.assertTrue(all(path == "C:/VS/bin" for _name, path in calls))

    def test_only_cl_missing_names_cl(self):
        cfg = self._cfg(configure_args=["-G", "NMake Makefiles"])
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host

        def fake_which(name, path=None):
            return "C:/VS/bin/nmake.exe" if name == "nmake" else None

        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.which", side_effect=fake_which):
            with self.assertRaises(ConfigError) as caught:
                preflight._check_nmake_environment(cfg, None)
        message = str(caught.exception)
        self.assertIn("cl", message)
        self.assertNotIn("nmake, cl", message)

    def test_check_config_wires_nmake_check(self):
        """check_config 端到端：Windows + NMake 生成器时返回配置错误。"""
        path = self.root / "ci.toml"
        path.write_text(
            "configure_args = [\"-G\", \"NMake Makefiles\"]\n"
            "[tools]\nmake = \"nmake\"\n[test]\nframework = \"none\"\n",
            encoding="utf-8")
        (self.root / "CMakeLists.txt").write_text(
            "project(test CXX)\n", encoding="utf-8")
        cfg = config.load_config(str(path))
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        with FakeWindowsHost(host, True), mock.patch(
                "cxx_tools.ci.preflight.require_tool"), \
                mock.patch("cxx_tools.ci.preflight.which",
                           return_value=None):
            with self.assertRaises(ConfigError) as caught:
                preflight.check_config(cfg)
        self.assertIn("vcvars", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
