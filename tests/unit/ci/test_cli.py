# -*- coding: utf-8 -*-
"""ci/cli 的单元测试。"""

import contextlib
import io
import json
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
        build_script = self.root / "build.sh"
        build_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        build_script.chmod(0o755)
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

    def test_config_jobs_is_used_by_dry_run(self):
        config = self.root / "jobs.toml"
        config.write_text(
            'jobs = 2\n[build]\nmode = "command"\ncommand = ["./build.sh"]\n'
            '[test]\nframework = "none"\n', encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["-c", str(config), "--dry-run"]), 0)
        self.assertIn("jobs: 2", out.getvalue())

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

    def test_main_gate_runs_before_build(self):
        from tests.support.ci.fakes import FakeTool
        gate_tool = FakeTool(
            str(self.root), name="gate", env_name="CXX_CI_GATE_INDEX")
        build_tool = FakeTool(
            str(self.root), name="build",
            create_file=str(self.root / "built.txt"))
        config = self.root / "gate.toml"
        config.write_text(
            '[gate]\ncommands = [["{0}"]]\n'
            '[build]\nmode = "command"\ncommand = ["{1}"]\n'
            '[test]\nframework = "none"\n'.format(
                gate_tool.config_path, build_tool.config_path),
            encoding="utf-8")
        self.assertEqual(cli.main(["-c", str(config)]), 0)
        self.assertTrue((self.root / "built.txt").is_file())
        self.assertIn(
            "CXX_CI_GATE_INDEX=1",
            Path(gate_tool.calls_path + ".env").read_text(encoding="utf-8"))
        self.assertTrue(
            (self.root / "ci-logs" / "gate" / "gate-01.log").is_file())

    def test_main_gate_failure_stops_pipeline_and_hook(self):
        from tests.support.ci.fakes import FakeTool
        gate_tool = FakeTool(
            str(self.root), name="gate-fail", exit_code=1)
        build_tool = FakeTool(
            str(self.root), name="build",
            create_file=str(self.root / "built.txt"))
        hook_tool = FakeTool(str(self.root), name="hook")
        config = self.root / "gate-fail.toml"
        config.write_text(
            '[gate]\ncommands = [["{0}"]]\n'
            '[build]\nmode = "command"\ncommand = ["{1}"]\n'
            '[test]\nframework = "none"\n'
            '[hooks]\npost = ["{2}"]\n'.format(
                gate_tool.config_path, build_tool.config_path,
                hook_tool.config_path),
            encoding="utf-8")
        self.assertEqual(cli.main(["-c", str(config)]), 1)
        self.assertFalse((self.root / "built.txt").exists())
        self.assertFalse(Path(build_tool.calls_path).exists())
        self.assertFalse(Path(hook_tool.calls_path).exists())

    def test_gate_is_not_executed_by_check_config_or_dry_run(self):
        from tests.support.ci.fakes import FakeTool
        gate_tool = FakeTool(str(self.root), name="gate")
        config = self.root / "gate-dry.toml"
        config.write_text(
            '[gate]\ncommands = [["{0}"]]\n'
            '[build]\nmode = "command"\ncommand = ["./build.sh"]\n'
            '[test]\nframework = "none"\n'.format(gate_tool.config_path),
            encoding="utf-8")
        for option in ("--check-config", "--dry-run"):
            self.assertEqual(cli.main(["-c", str(config), option]), 0)
            self.assertFalse(Path(gate_tool.calls_path).exists())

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


class TestCliProjectLock(unittest.TestCase):
    """CI3-8：CLI 的锁接线——第二实例退出 2、异常路径释放锁。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = self.root / "ci.toml"
        # 用当前解释器执行 ``pass`` 作为构建命令：POSIX 的 ``./build.sh`` 在
        # Windows 上不可执行，会让"成功流水线"用例在 Windows 上假失败。
        self.config.write_text(
            '[build]\nmode = "command"\ncommand = [%s, "-c", "pass"]\n'
            '[test]\nframework = "none"\n' % json.dumps(sys.executable),
            encoding="utf-8")
        self.lock_dir = self.root / "ci-logs"
        self._locks = []

    def tearDown(self):
        # Windows 上仍打开的锁文件句柄会阻止临时目录删除（CRT 打开文件不带
        # FILE_SHARE_DELETE），所以要在 cleanup 之前释放本次测试持有的锁。
        for held in self._locks:
            held.release()
        self._locks.clear()
        self._tmp.cleanup()

    def _hold_lock(self):
        from cxx_tools.ci.lock import ProjectLock
        holder = ProjectLock(str(self.lock_dir))
        holder.acquire()
        self._locks.append(holder)
        return holder

    def test_second_instance_returns_two(self):
        from cxx_tools.ci.lock import lock_path_for
        self._hold_lock()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["-c", str(self.config)])
        self.assertEqual(2, code)
        message = err.getvalue()
        self.assertIn("[cxx-ci] error:", message)
        self.assertIn("already running", message)
        self.assertIn(lock_path_for(str(self.lock_dir)), message)

    def test_lock_is_released_after_successful_run(self):
        from cxx_tools.ci.lock import ProjectLock
        self.assertEqual(0, cli.main(["-c", str(self.config)]))
        lock = ProjectLock(str(self.lock_dir))
        try:
            lock.acquire()
        finally:
            lock.release()

    def test_lock_is_released_when_pipeline_raises(self):
        from unittest import mock
        from cxx_tools.ci.lock import ProjectLock
        with mock.patch.object(cli, "_execute_pipeline",
                               side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                cli.main(["-c", str(self.config)])
        lock = ProjectLock(str(self.lock_dir))
        try:
            lock.acquire()
        finally:
            lock.release()

    def test_check_config_and_dry_run_do_not_take_lock(self):
        self._hold_lock()
        self.assertEqual(0, cli.main(["-c", str(self.config),
                                      "--check-config"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, cli.main(["-c", str(self.config), "--dry-run"]))
        self.assertIn("[dry-run]", out.getvalue())

    def test_subprocess_second_instance_returns_two(self):
        """真子进程 + 父进程持锁：锁确实跨进程互斥。"""
        import os
        import subprocess
        import sys
        from tests.support.bootstrap import REPO_ROOT
        from cxx_tools.ci.lock import lock_path_for
        self._hold_lock()
        env = dict(os.environ)
        src = str(Path(REPO_ROOT) / "src")
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
        completed = subprocess.run(
            [sys.executable, "-m", "cxx_tools.ci", "-c", str(self.config)],
            cwd=str(self.root), env=env, capture_output=True, text=True)
        self.assertEqual(2, completed.returncode, completed.stderr)
        self.assertIn("already running", completed.stderr)
        self.assertIn(lock_path_for(str(self.lock_dir)), completed.stderr)
