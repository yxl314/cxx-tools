# -*- coding: utf-8 -*-
"""ci_tool/constants 的单元测试。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci import constants


class TestConstants(unittest.TestCase):
    """配置模式枚举与缺省值是对外契约。"""

    def test_default_jobs_is_positive_int(self):
        self.assertIsInstance(constants.DEFAULT_JOBS, int)
        self.assertGreaterEqual(constants.DEFAULT_JOBS, 1)

    def test_modes_include_documented_values(self):
        self.assertIn("auto", constants.BUILD_MODES)
        self.assertIn("cmake", constants.BUILD_SYSTEMS)
        self.assertIn("custom", constants.FRAMEWORKS)


if __name__ == "__main__":
    unittest.main()
