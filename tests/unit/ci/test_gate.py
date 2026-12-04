# -*- coding: utf-8 -*-
"""ci/gate 的解析与执行测试。"""

import os
from pathlib import Path
import tempfile
import unittest

from cxx_tools.ci import config, gate
from cxx_tools.common.errors import ConfigError
from tests.support.ci.fakes import FakeTool


class TestParseGate(unittest.TestCase):
    """gate 配置只接受非空 argv 命令列表。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "CMakeLists.txt").write_text(
            "project(test CXX)\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _load(self, text):
        path = self.root / "ci.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def test_absent_gate_is_disabled(self):
        self.assertIsNone(self._load("")["gate"])

    def test_commands_and_default_timeout_are_parsed(self):
        cfg = self._load(
            '[gate]\ncommands = [["scripts/check.sh"], '
            '["python3", "scripts/check.py"]]\n')
        self.assertEqual(cfg["gate"]["commands"], [
            ["scripts/check.sh"],
            ["python3", "scripts/check.py"],
        ])
        self.assertEqual(cfg["gate"]["timeout_sec"], 300)

    def test_explicit_timeout_is_kept(self):
        cfg = self._load(
            '[gate]\ncommands = [["true"]]\ntimeout_sec = 7\n')
        self.assertEqual(cfg["gate"]["timeout_sec"], 7)

    def test_invalid_gate_shapes_are_rejected(self):
        cases = (
            "[gate]\n",
            "[gate]\ncommands = []\n",
            '[gate]\ncommands = "true"\n',
            '[gate]\ncommands = ["true"]\n',
            '[gate]\ncommands = [[""]]\n',
            '[gate]\ncommands = [["true"]]\ntimeout_sec = 0\n',
            '[gate]\ncommands = [["true"]]\nunknown = 1\n',
        )
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ConfigError):
                    self._load(text)


class TestRunGate(unittest.TestCase):
    """门禁按顺序执行，失败不进入流水线。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.log_dir = self.root / "logs"

    def tearDown(self):
        self._tmp.cleanup()

    def _cfg(self, tools, timeout=5):
        return {
            "gate": {
                "commands": [[tool.path] for tool in tools],
                "timeout_sec": timeout,
            },
            "root": str(self.root),
            "build": str(self.root / "build"),
            "output": {"dir": str(self.log_dir)},
        }

    def _env(self):
        return dict(os.environ, JOBS="4")

    def test_all_commands_run_and_environment_is_injected(self):
        first = FakeTool(
            str(self.root), name="gate-one",
            env_name="CXX_CI_GATE_INDEX")
        second = FakeTool(
            str(self.root), name="gate-two",
            env_name="CXX_CI_GATE_INDEX")
        self.assertTrue(gate.run_gate(
            self._cfg([first, second]), self._env()))
        self.assertTrue(Path(first.calls_path).is_file())
        self.assertTrue(Path(second.calls_path).is_file())
        first_env = Path(first.calls_path + ".env").read_text(
            encoding="utf-8")
        second_env = Path(second.calls_path + ".env").read_text(
            encoding="utf-8")
        self.assertIn("CXX_CI_GATE_INDEX=1", first_env)
        self.assertIn("CXX_CI_GATE_INDEX=2", second_env)
        self.assertTrue((self.log_dir / "gate" / "gate-01.log").is_file())
        self.assertTrue((self.log_dir / "gate" / "gate-02.log").is_file())

    def test_one_failure_does_not_skip_later_gates(self):
        failed = FakeTool(
            str(self.root), name="gate-fail", exit_code=1)
        passed = FakeTool(
            str(self.root), name="gate-pass", exit_code=0)
        self.assertFalse(gate.run_gate(
            self._cfg([failed, passed]), self._env()))
        self.assertTrue(Path(failed.calls_path).is_file())
        self.assertTrue(Path(passed.calls_path).is_file())
        self.assertTrue((self.log_dir / "gate" / "gate-01.log").is_file())
        self.assertTrue((self.log_dir / "gate" / "gate-02.log").is_file())

    def test_no_gate_is_success(self):
        self.assertTrue(gate.run_gate({"gate": None}, self._env()))


if __name__ == "__main__":
    unittest.main()
