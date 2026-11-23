# -*- coding: utf-8 -*-
"""ci_tool/stages/test 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci.errors import StageError
from cxx_tools.ci.stages.test import TestStage


class TestTest(unittest.TestCase):
    """测试阶段的跳过、计划与运行期前提。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "build").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _cfg(self, test, tools=None):
        return {"root": str(self.root), "build": str(self.root / "build"),
                "test": test, "tools": tools or {"ctest": "ctest"},
                "output": {"test": "all", "dir": None}}

    def test_skip_reason_none_when_no_tests(self):
        stage = TestStage()
        self.assertEqual(stage.skip_reason({"test": None}), "no tests configured")
        self.assertEqual(stage.skip_reason({"test": {"framework": "none"}}),
                         "no tests configured")
        self.assertIsNone(stage.skip_reason(
            {"test": {"framework": "custom", "commands": []}}))

    def test_plan_ctest_includes_parallel_and_args(self):
        test = {"framework": "ctest", "args": [],
                "cwd": str(self.root / "build"), "env": {}, "commands": [],
                "executables": []}
        steps = TestStage().plan(self._cfg(test), 3)
        self.assertEqual(steps[0].command,
                         ("ctest", "--output-on-failure", "--parallel", "3"))

    def test_plan_custom_wraps_each_command(self):
        test = {"framework": "custom",
                "commands": [("sh", "-c", "true")],
                "cwd": str(self.root), "env": {}, "args": [],
                "executables": []}
        steps = TestStage().plan(self._cfg(test), 1)
        self.assertEqual(steps[0].command, ("sh", "-c", "true"))

    def test_prepare_missing_cwd_raises(self):
        test = {"framework": "custom", "commands": [["true"]],
                "cwd": str(self.root / "missing"), "env": {}, "args": [],
                "executables": []}
        with self.assertRaises(StageError):
            TestStage().prepare(self._cfg(test), {}, 1)

    def test_execute_gtest_missing_binary_raises(self):
        test = {"framework": "gtest", "executables": ["build/missing_*"],
                "cwd": str(self.root), "env": {}, "args": [], "commands": []}
        with self.assertRaises(StageError):
            TestStage().execute(self._cfg(test), {}, 1)

    def test_tools_returns_driver_for_each_framework(self):
        stage = TestStage()
        ctest = {"test": {"framework": "ctest", "commands": [],
                          "executables": []},
                 "tools": {"ctest": "ctest"}}
        self.assertEqual(stage.tools(ctest), ["ctest"])
        gtest = {"test": {"framework": "gtest", "commands": [],
                          "executables": ["build/app"]},
                 "tools": {"ctest": "ctest"}}
        self.assertEqual(stage.tools(gtest), [])
        custom = {"test": {"framework": "custom",
                           "commands": [("make", "check"),
                                        ("./tests/run",)],
                           "executables": []},
                  "tools": {"ctest": "ctest"}}
        self.assertEqual(stage.tools(custom), ["make"])

    def test_prepare_sets_offscreen_platform_for_qtest(self):
        test = {"framework": "qtest", "commands": [], "executables": [],
                "cwd": str(self.root), "env": {"A": "b"}, "args": []}
        cfg = {"root": str(self.root), "build": str(self.root / "build"),
               "test": test, "tools": {"ctest": "ctest"},
               "output": {"test": "all", "dir": None}}
        env = TestStage().prepare(cfg, {}, 2)
        self.assertEqual(env["QT_QPA_PLATFORM"], "offscreen")
        self.assertEqual(env["A"], "b")
        self.assertEqual(env["JOBS"], "2")


if __name__ == "__main__":
    unittest.main()
