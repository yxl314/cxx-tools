# -*- coding: utf-8 -*-
"""CI 后置扩展脚本的集成流程：执行时机、环境变量与退出码。"""

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci import main
from tests.support.ci.fakes import FakeTool


class TestHookFlow(unittest.TestCase):
    """hooks.post 在流水线之后运行，失败语义正确。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.build_tool = FakeTool(str(self.root), name="fake-build")
        self.hook = FakeTool(
            str(self.root), name="fake-hook", env_name="CXX_CI_RESULT")
        self.config = self.root / "ci.toml"
        self._write_config()

    def tearDown(self):
        self._tmp.cleanup()

    def _write_config(self, build_exit=0, hook_exit=0):
        self.build_tool.exit_code = build_exit
        self.hook.exit_code = hook_exit
        # FakeTool 在构造时读取 spec；测试内改属性需要重新安装。
        self.build_tool = FakeTool(
            str(self.root), name="fake-build", exit_code=build_exit)
        self.hook = FakeTool(
            str(self.root), name="fake-hook", exit_code=hook_exit,
            env_name="CXX_CI_RESULT")
        self.config.write_text(
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'
            '[hooks]\npost = ["{1}"]\ntimeout_sec = 10\n'.format(
                self.build_tool.config_path, self.hook.config_path),
            encoding="utf-8")

    def _run(self, extra=None):
        argv = ["-c", str(self.config)]
        if extra:
            argv.extend(extra)
        return main(argv)

    def test_hook_runs_after_success_and_receives_result(self):
        self._write_config()
        self.assertEqual(self._run(), 0)
        env_path = Path(self.hook.calls_path + ".env")
        self.assertTrue(env_path.is_file())
        self.assertIn("CXX_CI_RESULT=success", env_path.read_text(
            encoding="utf-8"))
        self.assertTrue((self.root / "ci-logs" / "hooks" / "post.log").is_file())

    def test_hook_runs_after_pipeline_failure(self):
        self._write_config(build_exit=1)
        self.assertEqual(self._run(), 1)
        env_path = Path(self.hook.calls_path + ".env")
        self.assertIn("CXX_CI_RESULT=failure", env_path.read_text(
            encoding="utf-8"))

    def test_hook_failure_fails_successful_pipeline(self):
        self._write_config(hook_exit=1)
        self.assertEqual(self._run(), 1)

    def test_dry_run_and_check_config_do_not_execute_hook(self):
        for option in ("--dry-run", "--check-config"):
            self.assertEqual(self._run([option]), 0)
            self.assertFalse(Path(self.hook.calls_path).exists())


if __name__ == "__main__":
    unittest.main()
