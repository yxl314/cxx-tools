# -*- coding: utf-8 -*-
"""common/exit_codes 的单元测试。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import exit_codes


class TestExitCodes(unittest.TestCase):
    """退出码是 CLI 的对外契约。"""

    def test_interrupted_matches_shell_convention(self):
        self.assertEqual(exit_codes.EXIT_INTERRUPTED, 130)

    def test_command_missing_matches_shell_convention(self):
        self.assertEqual(exit_codes.EXIT_COMMAND_MISSING, 127)

    def test_codes_are_distinct(self):
        self.assertNotEqual(exit_codes.EXIT_INTERRUPTED,
                            exit_codes.EXIT_COMMAND_MISSING)


if __name__ == "__main__":
    unittest.main()
