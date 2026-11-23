# -*- coding: utf-8 -*-
"""ci_tool/stages/configure 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci.stages.configure import ConfigureStage
from tests.support.ci.fakes import StubCommand


class TestConfigure(unittest.TestCase):
    """configure 计划命令与执行前建目录。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _cfg(self, build_system="cmake"):
        if build_system == "cmake":
            (self.root / "CMakeLists.txt").write_text("project(x)\n",
                                                      encoding="utf-8")
            project_file = str(self.root / "CMakeLists.txt")
        else:
            (self.root / "app.pro").write_text("SOURCES += m.cpp\n",
                                               encoding="utf-8")
            project_file = str(self.root / "app.pro")
        return {
            "root": str(self.root),
            "build_system": build_system,
            "project_file": project_file,
            "build": str(self.root / "build"),
            "configure_args": [],
            "build_config": {"mode": "auto"},
            "tools": {"cmake": "cmake", "qmake": "qmake"},
            "output": {"build": "all", "dir": None},
            "test_project": None,
        }

    def test_plan_cmake_uses_cmake_with_source_dir(self):
        """plan() 返回的 argv 是 dry-run 展示的对外契约（传给 cmake）。"""
        steps = ConfigureStage().plan(self._cfg(), 1)
        self.assertEqual(steps[0].command, ("cmake", str(self.root)))

    def test_plan_qmake_uses_project_file(self):
        steps = ConfigureStage().plan(self._cfg("qmake"), 1)
        self.assertEqual(steps[0].command[0], "qmake")
        self.assertEqual(steps[0].command[1], str(self.root / "app.pro"))

    def test_skip_reason_only_for_custom_build(self):
        stage = ConfigureStage()
        self.assertIsNone(stage.skip_reason(self._cfg()))
        self.assertEqual(stage.skip_reason({"build_config": {"mode": "command"}}),
                         "custom build")

    def test_execute_creates_build_dir_before_running(self):
        cfg = self._cfg()
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.base.run_command", stub):
            self.assertTrue(ConfigureStage().execute(cfg, {}, 1))
        self.assertTrue((self.root / "build").is_dir())

    def test_execute_reports_build_dir_creation_failure(self):
        from unittest import mock
        from cxx_tools.ci.errors import StageError
        cfg = self._cfg()
        with mock.patch("os.makedirs", side_effect=OSError("denied")):
            with self.assertRaises(StageError):
                ConfigureStage().execute(cfg, {}, 1)

    def test_execute_returns_false_when_step_fails(self):
        cfg = self._cfg()
        stub = StubCommand(False)
        with mock.patch("cxx_tools.ci.stages.base.run_command", stub):
            self.assertFalse(ConfigureStage().execute(cfg, {}, 1))

    def test_execute_reuses_existing_build_dir(self):
        import os
        cfg = self._cfg()
        os.makedirs(cfg["build"])
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.base.run_command", stub):
            self.assertTrue(ConfigureStage().execute(cfg, {}, 1))


if __name__ == "__main__":
    unittest.main()
