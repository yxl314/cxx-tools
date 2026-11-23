# -*- coding: utf-8 -*-
"""ci 命令行入口冒烟测试（外部工具用 tests/support 假工具）。"""

from pathlib import Path
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup, subprocess_env

setup()

from tests.support.ci.fakes import FakeTool

CMD = [sys.executable, "-m", "cxx_tools.ci"]


def _decode(data):
    return (data or b"").decode("utf-8", "replace")


def _run_cli(args, cwd=None):
    process = subprocess.Popen(
        args, cwd=None if cwd is None else str(cwd), env=subprocess_env(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stdout, stderr = process.communicate(timeout=60)
    return process.returncode, _decode(stdout), _decode(stderr)


def _write_config(root, command):
    lines = [
        "[build]",
        'mode = "command"',
        'command = ["{0}"]'.format(command),
        "",
        "[test]",
        'framework = "none"',
        "",
    ]
    path = Path(root) / "ci.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


class TestCiCli(unittest.TestCase):
    """``python -m cxx_tools.ci`` 的核心流程可走通。"""

    def test_help_exits_zero(self):
        code, stdout, _stderr = _run_cli(CMD + ["--help"])
        self.assertEqual(code, 0)
        self.assertIn("Clean/configure/build/test", stdout)

    def test_version_exits_zero(self):
        code, stdout, _stderr = _run_cli(CMD + ["--version"])
        self.assertEqual(code, 0)
        self.assertIn("cxx-ci", stdout)

    def test_config_uses_only_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(str(tmp), name="fake-build")
            _write_config(tmp, tool.config_path)
            code, _stdout, _stderr = _run_cli(CMD + ["-c", "ci.toml"], tmp)
            self.assertEqual(code, 0)
            code, _stdout, _stderr = _run_cli(CMD + ["ci.toml"], tmp)
            self.assertEqual(code, 2)

    def test_minimal_project_builds_and_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(str(tmp), name="fake-build",
                            create_file=str(Path(tmp) / "built.txt"))
            _write_config(tmp, tool.config_path)
            code, _stdout, stderr = _run_cli(CMD + ["-c", "ci.toml"], tmp)
            self.assertEqual(code, 0, stderr)
            self.assertTrue((Path(tmp) / "built.txt").is_file())

    @unittest.skipIf(
        os.name == "nt",
        "Windows 的 Popen.send_signal 不支持 SIGINT；130 由入口的 "
        "KeyboardInterrupt 处理保证，这里无法用管道子进程投递 Ctrl-C")
    def test_ctrl_c_exits_130_cleanly(self):
        """等慢工具写出 ready 标记（带截止时间）后再发 SIGINT。"""
        with tempfile.TemporaryDirectory() as tmp:
            ready = Path(tmp) / "ready.txt"
            tool = FakeTool(str(tmp), name="slow-build", sleep=5,
                            create_file=str(ready))
            _write_config(tmp, tool.config_path)
            process = subprocess.Popen(
                CMD + ["-c", "ci.toml"], cwd=tmp, env=subprocess_env(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline and not ready.is_file():
                    time.sleep(0.02)
                self.assertTrue(ready.is_file(), "slow tool did not start")
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=30)
                stdout = _decode(stdout)
                stderr = _decode(stderr)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=30)
        self.assertEqual(process.returncode, 130)
        self.assertNotIn("Traceback", stderr)


if __name__ == "__main__":
    unittest.main()
