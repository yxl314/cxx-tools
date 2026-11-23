# -*- coding: utf-8 -*-
"""ci_tool/stages/build 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci.errors import StageError
from cxx_tools.ci.stages.build import BuildStage
from tests.support.ci.fakes import StubCommand


class TestBuild(unittest.TestCase):
    """build 计划命令与运行期前提。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _custom_cfg(self):
        return {
            "root": str(self.root),
            "build_config": {"mode": "command",
                             "command": ("./build.sh",)},
            "output": {"build": "all", "dir": None},
            "test_project": None,
            "tools": {},
        }

    def _auto_cfg(self):
        (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                  encoding="utf-8")
        return {
            "root": str(self.root),
            "build_system": "cmake",
            "project_file": str(self.root / "CMakeLists.txt"),
            "build": str(self.root / "build"),
            "build_args": [],
            "build_config": {"mode": "auto"},
            "configure_args": [],
            "output": {"build": "all", "dir": None},
            "test_project": None,
            "tools": {"cmake": "cmake", "make": "make"},
        }

    def test_plan_custom_command_uses_configured_argv(self):
        """plan() 返回的 argv 是 dry-run 展示的对外契约（传给子进程）。"""
        steps = BuildStage().plan(self._custom_cfg(), 1)
        self.assertEqual(steps[0].command, ("./build.sh",))

    def test_plan_cmake_uses_parallel_flag(self):
        """plan() 返回的 argv 是 dry-run 展示的对外契约（传给 cmake）。"""
        steps = BuildStage().plan(self._auto_cfg(), 4)
        self.assertEqual(steps[0].command, ("cmake", "--build", ".",
                                            "--parallel", "4"))

    def test_prepare_requires_build_dir_in_auto_mode(self):
        with self.assertRaises(StageError):
            BuildStage().prepare(self._auto_cfg(), {}, 1)

    def test_execute_custom_mode_runs_step(self):
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.base.run_command", stub):
            self.assertTrue(BuildStage().execute(self._custom_cfg(), {}, 1))
        self.assertTrue(stub.calls)

    def test_plan_cmake_appends_user_arguments(self):
        cfg = self._auto_cfg()
        cfg["build_args"] = ["--", "-j4"]
        steps = BuildStage().plan(cfg, 2)
        self.assertEqual(steps[0].command,
                         ("cmake", "--build", ".", "--parallel", "2",
                          "--", "-j4"))
        cfg["build_args"] = ["-j4"]
        steps = BuildStage().plan(cfg, 0)
        self.assertEqual(steps[0].command,
                         ("cmake", "--build", ".", "--", "-j4"))

    def test_plan_qmake_uses_make_and_jobs_flag(self):
        cfg = self._auto_cfg()
        cfg["build_system"] = "qmake"
        cfg["project_file"] = str(self.root / "app.pro")
        cfg["build_args"] = []
        steps = BuildStage().plan(cfg, 3)
        self.assertEqual(steps[0].command, ("make", "-j3"))

    def test_tools_returns_configured_build_tools(self):
        self.assertEqual(BuildStage().tools(self._auto_cfg()), ["cmake"])
        custom = self._custom_cfg()
        custom["build_config"]["command"] = ("make", "all")
        self.assertEqual(BuildStage().tools(custom), ["make"])
        custom["build_config"]["command"] = ("./build.sh",)
        self.assertEqual(BuildStage().tools(custom), [])

    def test_prepare_passes_when_build_dir_exists(self):
        import os
        cfg = self._auto_cfg()
        os.makedirs(cfg["build"])
        self.assertEqual(BuildStage().prepare(cfg, {"A": "b"}, 1), {"A": "b"})

    def test_describe_notes_non_root_working_directory(self):
        import os
        cfg = self._auto_cfg()
        os.makedirs(cfg["build"])
        lines = BuildStage().describe(cfg, 1)
        self.assertTrue(lines)


if __name__ == "__main__":
    unittest.main()
