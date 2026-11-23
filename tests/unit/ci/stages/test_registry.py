# -*- coding: utf-8 -*-
"""ci_tool/stages/registry 的单元测试。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci.stages import registry


class TestRegistry(unittest.TestCase):
    """阶段注册表是 CLI 与预检的单一事实来源。"""

    def test_stage_names_keep_pipeline_order(self):
        self.assertEqual(registry.stage_names(),
                         ("clean", "configure", "build", "test"))

    def test_select_returns_requested_stages_in_registry_order(self):
        names = [stage.name for stage in registry.select({"test", "clean"})]
        self.assertEqual(names, ["clean", "test"])


if __name__ == "__main__":
    unittest.main()
