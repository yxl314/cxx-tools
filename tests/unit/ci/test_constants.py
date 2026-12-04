# -*- coding: utf-8 -*-
"""ci/constants 的单元测试。"""

import unittest


from cxx_tools.ci import constants
from cxx_tools.common import buildtools


class TestConstants(unittest.TestCase):
    """配置模式枚举与缺省值是对外契约。"""

    def test_modes_include_documented_values(self):
        self.assertIn("auto", constants.BUILD_MODES)
        self.assertIn("cmake", buildtools.BUILD_SYSTEMS)


if __name__ == "__main__":
    unittest.main()
