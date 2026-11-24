# -*- coding: utf-8 -*-
"""ci 完整流水线的集成测试（外部工具用 tests/support 假工具）。"""

from pathlib import Path
import contextlib
import io as io_module
import os
import tempfile
import unittest


from cxx_tools.ci.cli import main
from tests.support.ci.fakes import FakeTool


def _run(config, extra=None):
    """在进程内跑一次流水线，返回 (退出码, stdout)。"""
    out = io_module.StringIO()
    argv = ["-c", str(config)]
    if extra:
        argv.extend(extra)
    with contextlib.redirect_stdout(out):
        code = main(argv)
    return code, out.getvalue()


class TestCiPipeline(unittest.TestCase):
    """clean/configure/build/test 复合流程可走通，失败路径退出码正确。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.build_tool = FakeTool(
            str(self.root), name="fake-build",
            create_file=str(self.root / "built.txt"),
            create_text="built\n", env_name="JOBS")

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, text):
        path = self.root / name
        if not path.parent.is_dir():
            os.makedirs(str(path.parent))
        path.write_text(text, encoding="utf-8")
        return path

    def _config(self, extra=""):
        return self._write("ci.toml",
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "custom"\ncommands = [["{1}"]\n]\n'
            '{2}'.format(self.build_tool.config_path, self.build_tool.config_path, extra))

    def test_pipeline_happy_path_runs_build_and_test(self):
        code, _output = _run(self._config())
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "built.txt").is_file())
        self.assertTrue((self.root / "ci-logs" / "build.log").is_file())

    def test_build_failure_returns_one(self):
        failing = FakeTool(str(self.root), name="fake-fail", exit_code=1)
        config = self._write("ci.toml",
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(failing.config_path))
        code, _output = _run(config)
        self.assertEqual(code, 1)

    def test_test_failure_returns_one(self):
        failing = FakeTool(str(self.root), name="fake-test", exit_code=1)
        config = self._write("ci.toml",
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "custom"\ncommands = [["{1}"]]\n'.format(
                self.build_tool.config_path, failing.config_path))
        code, _output = _run(config)
        self.assertEqual(code, 1)

    def test_check_config_does_not_create_artifacts(self):
        config = self._config()
        code, _output = _run(config, ["--check-config"])
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "built.txt").exists())
        self.assertFalse((self.root / "ci-logs").exists())

    def test_dry_run_does_not_create_artifacts(self):
        code, _output = _run(self._config(), ["--dry-run"])
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "built.txt").exists())
        self.assertFalse((self.root / "ci-logs").exists())

    def test_script_path_with_spaces_runs(self):
        scripts = self.root / "scripts dir"
        scripts.mkdir()
        script = FakeTool(str(scripts), name="run me",
                          create_file=str(self.root / "script-ran.txt"))
        config = self._write("ci.toml",
            '[build]\nmode = "script"\nscript = "scripts dir/{0}"\n'
            '[test]\nframework = "none"\n'.format(
                os.path.basename(script.path)))
        code, _output = _run(config)
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "script-ran.txt").is_file())

    def test_jobs_are_passed_to_stage_environment(self):
        config = self._write(
            "ci.toml",
            'jobs = 2\n[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(
                self.build_tool.config_path))
        code, _output = _run(config)
        self.assertEqual(code, 0)
        env_file = Path(self.build_tool.calls_path + ".env")
        self.assertTrue(env_file.is_file())
        self.assertIn("JOBS=2", env_file.read_text(encoding="utf-8"))

    def test_missing_configure_tool_is_config_error_before_clean(self):
        pro = self._write("app.pro", "SOURCES += main.cpp\n")
        build_dir = self.root / "build" / "ci"
        build_dir.mkdir(parents=True)
        marker = build_dir / "sentinel"
        marker.write_text("keep\n", encoding="utf-8")
        config = self._write("ci.toml",
            'project_file = "app.pro"\nbuild_dir = "build/ci"\n'
            '[tools]\nqmake = "definitely-missing-qmake"\n'
            '[test]\nframework = "none"\n')
        code, _output = _run(config)
        self.assertEqual(code, 2)
        self.assertTrue(marker.is_file())


if __name__ == "__main__":
    unittest.main()
