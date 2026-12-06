# -*- coding: utf-8 -*-
"""ci/env 的单元测试：注入变量在 Windows 上不产生大小写重复键（CI-3）。"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock


from cxx_tools.ci import cli, env as ci_env, gate, hooks
from cxx_tools.common import host as common_host
from tests.support.ci.fakes import FakeWindowsHost


class TestEnvHelpers(unittest.TestCase):
    """大小写不敏感的写入/读取与平台语义一致。"""

    def test_set_env_keeps_distinct_keys_on_posix(self):
        with FakeWindowsHost(common_host, False):
            target = {"jobs": "8"}
            ci_env.set_env(target, "JOBS", "4")
        self.assertEqual({"jobs": "8", "JOBS": "4"}, target)

    def test_set_env_reuses_case_variant_key_on_windows(self):
        with FakeWindowsHost(common_host, True):
            target = {"jobs": "8"}
            ci_env.set_env(target, "JOBS", "4")
        self.assertEqual({"jobs": "4"}, target)

    def test_set_env_adds_key_when_absent_on_windows(self):
        with FakeWindowsHost(common_host, True):
            target = {}
            ci_env.set_env(target, "JOBS", "4")
        self.assertEqual({"JOBS": "4"}, target)

    def test_get_env_matches_case_insensitively_on_windows(self):
        with FakeWindowsHost(common_host, True):
            self.assertEqual("8", ci_env.get_env({"Path": "8"}, "PATH"))
        with FakeWindowsHost(common_host, False):
            self.assertIsNone(ci_env.get_env({"Path": "8"}, "PATH"))


class TestGateAndHookInjection(unittest.TestCase):
    """gate/hook 的 CXX_CI_* 注入复用大小写变体键名。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = {
            "gate": {"commands": [["dummy"]], "timeout_sec": 5},
            "hooks": {"post": ["dummy"], "timeout_sec": 5},
            "root": str(self.root),
            "build": str(self.root / "build"),
            "output": {"dir": str(self.root / "logs")},
        }

    def test_gate_injection_reuses_case_variant_keys_on_windows(self):
        captured = {}

        def fake_run(command, cwd, timeout_sec, env, **_kwargs):
            captured.update(env)
            return 0

        with FakeWindowsHost(common_host, True), \
                mock.patch.object(gate, "run_script_command", fake_run):
            self.assertTrue(gate.run_gate(
                self.cfg, {"jobs": "8", "cxx_ci_gate_index": "old"}))
        self.assertEqual("8", captured["jobs"])
        self.assertEqual("1", captured["cxx_ci_gate_index"])
        self.assertEqual(["jobs"],
                         [key for key in captured if key.casefold() == "jobs"])
        self.assertEqual(
            ["cxx_ci_gate_index"],
            [key for key in captured
             if key.casefold() == "cxx_ci_gate_index"])

    def test_hook_injection_reuses_case_variant_keys_on_windows(self):
        captured = {}

        def fake_run(command, cwd, timeout_sec, env, **_kwargs):
            captured.update(env)
            return 0

        with FakeWindowsHost(common_host, True), \
                mock.patch.object(hooks, "run_script_command", fake_run):
            self.assertEqual(0, hooks.run_post_hook(
                self.cfg, {"jobs": "8", "cxx_ci_result": "old"}, False))
        self.assertEqual("8", captured["jobs"])
        self.assertEqual("success", captured["cxx_ci_result"])
        self.assertEqual(
            ["cxx_ci_result"],
            [key for key in captured
             if key.casefold() == "cxx_ci_result"])


class TestCliInjection(unittest.TestCase):
    """cli 计算出的基础环境里 JOBS 只有一个键。"""

    def test_windows_jobs_injection_reuses_case_variant_key(self):
        cfg = {
            "env": {"jobs": "8"},
            "jobs": 2,
            "build_config": {"mode": "auto"},
            "test": None,
            "gate": None,
            "hooks": None,
        }
        captured = []

        def fake_run_stage(name, cfg_arg, env, jobs):
            captured.append(env)
            return True

        with FakeWindowsHost(common_host, True), \
                mock.patch.object(cli, "load_config", return_value=cfg), \
                mock.patch.object(cli, "check_config"), \
                mock.patch.object(cli, "print_header"), \
                mock.patch.object(cli, "run_stage", side_effect=fake_run_stage):
            code = cli._run(["-c", "unused.toml"])
        self.assertEqual(0, code)
        self.assertTrue(captured)
        for env in captured:
            self.assertEqual(["jobs"],
                             [key for key in env if key.casefold() == "jobs"])
            self.assertEqual("2", env["jobs"])


if __name__ == "__main__":
    unittest.main()
