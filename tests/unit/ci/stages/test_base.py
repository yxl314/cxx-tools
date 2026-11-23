# -*- coding: utf-8 -*-
"""ci_tool/stages/base 的单元测试。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci.stages.base import Stage


class TestBase(unittest.TestCase):
    """阶段基类的默认契约。"""

    def test_plan_is_abstract(self):
        with self.assertRaises(NotImplementedError):
            Stage().plan({}, 1)

    def test_tools_defaults_to_empty_and_skip_reason_to_none(self):
        self.assertEqual(Stage().tools({}), [])
        self.assertIsNone(Stage().skip_reason({}))

    def test_prepare_returns_env_unchanged(self):
        env = {"A": "b"}
        self.assertIs(Stage().prepare({}, env, 1), env)


if __name__ == "__main__":
    unittest.main()
