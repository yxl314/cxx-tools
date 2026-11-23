# -*- coding: utf-8 -*-
"""ci_tool/stages/clean 的单元测试。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci.stages.clean import CleanStage


class TestClean(unittest.TestCase):
    """clean 阶段删除目标的可观察结果。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_execute_removes_directory_and_file(self):
        target_dir = self.root / "build"
        target_dir.mkdir()
        target_file = self.root / "artifact.txt"
        target_file.write_text("x\n", encoding="utf-8")
        cfg = {"root": str(self.root),
               "clean_targets": [str(target_dir), str(target_file)]}
        self.assertTrue(CleanStage().execute(cfg, {}, 1))
        self.assertFalse(target_dir.exists())
        self.assertFalse(target_file.exists())

    def test_execute_missing_target_is_ok(self):
        cfg = {"root": str(self.root),
               "clean_targets": [str(self.root / "missing")]}
        self.assertTrue(CleanStage().execute(cfg, {}, 1))

    def test_describe_reports_nothing_when_no_targets(self):
        self.assertEqual(CleanStage().describe({"root": str(self.root),
                                                "clean_targets": []}, 1),
                         ["clean: nothing"])

    def test_plan_is_empty(self):
        self.assertEqual(CleanStage().plan({"root": str(self.root)}, 1), [])

    def test_execute_empty_targets_returns_true(self):
        cfg = {"root": str(self.root), "clean_targets": []}
        self.assertTrue(CleanStage().execute(cfg, {}, 1))

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_execute_removes_symlink(self):
        target = self.root / "link"
        os.symlink(str(self.root / "missing"), str(target))
        cfg = {"root": str(self.root), "clean_targets": [str(target)]}
        self.assertTrue(CleanStage().execute(cfg, {}, 1))
        self.assertFalse(os.path.lexists(str(target)))

    def test_execute_removal_failure_returns_false(self):
        from unittest import mock
        target = self.root / "build"
        target.mkdir()
        cfg = {"root": str(self.root), "clean_targets": [str(target)]}
        with mock.patch("shutil.rmtree", side_effect=OSError("denied")):
            self.assertFalse(CleanStage().execute(cfg, {}, 1))


if __name__ == "__main__":
    unittest.main()
