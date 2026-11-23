# -*- coding: utf-8 -*-
"""错误类型体系与退出码映射的单元测试。

合并前 audit / ci / standardize / pkg 各有一份 errors 测试；异常基类与退出码
现在只有 common.errors 一份映射，领域异常名在各工具包内保留。
"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit import errors as audit_errors
from cxx_tools.ci import errors as ci_errors
from cxx_tools.common import errors as common_errors
from cxx_tools.pkg import errors as pkg_errors
from cxx_tools.standardize import errors as standardize_errors


class TestErrorHierarchy(unittest.TestCase):
    """公共基类、领域异常名与既有继承契约。"""

    def test_common_base_and_exit_codes(self):
        self.assertTrue(issubclass(common_errors.ConfigError,
                                   common_errors.ToolError))
        self.assertTrue(issubclass(common_errors.RunError,
                                   common_errors.ToolError))
        self.assertEqual(2, common_errors.ConfigError.exit_code)
        self.assertEqual(1, common_errors.RunError.exit_code)
        self.assertEqual(1, common_errors.ToolError.exit_code)

    def test_audit_errors_keep_stdlib_bases(self):
        self.assertTrue(issubclass(audit_errors.ConfigError, ValueError))
        self.assertTrue(issubclass(audit_errors.BuildError, RuntimeError))
        self.assertEqual(2, audit_errors.ConfigError.exit_code)
        self.assertEqual(1, audit_errors.BuildError.exit_code)

    def test_audit_errors_carry_message(self):
        with self.assertRaises(audit_errors.ConfigError) as raised:
            raise audit_errors.ConfigError("bad config")
        self.assertEqual(str(raised.exception), "bad config")

    def test_ci_errors_distinct_types(self):
        self.assertNotEqual(ci_errors.ConfigError, ci_errors.StageError)
        self.assertTrue(issubclass(ci_errors.ConfigError,
                                   common_errors.ConfigError))
        self.assertTrue(issubclass(ci_errors.StageError,
                                   common_errors.RunError))
        self.assertEqual(2, ci_errors.ConfigError.exit_code)
        self.assertEqual(1, ci_errors.StageError.exit_code)

    def test_standardize_error_is_run_error(self):
        self.assertTrue(issubclass(standardize_errors.StandardizeError,
                                   common_errors.RunError))
        self.assertEqual("bad config",
                         str(standardize_errors.StandardizeError("bad config")))

    def test_pkg_config_error_inherits_pack_error_and_maps_to_two(self):
        self.assertTrue(issubclass(pkg_errors.ConfigError,
                                   pkg_errors.PackError))
        self.assertEqual(2, pkg_errors.ConfigError.exit_code)
        with self.assertRaises(pkg_errors.PackError):
            raise pkg_errors.ConfigError("configuration failure")

    def test_every_tool_error_is_tool_error(self):
        for cls in (audit_errors.ConfigError, audit_errors.BuildError,
                    ci_errors.ConfigError, ci_errors.StageError,
                    standardize_errors.StandardizeError,
                    pkg_errors.PackError, pkg_errors.ConfigError):
            with self.subTest(cls=cls.__name__):
                self.assertTrue(issubclass(cls, common_errors.ToolError))

    def test_messages_are_preserved(self):
        for cls in (ci_errors.ConfigError, ci_errors.StageError,
                    pkg_errors.PackError):
            with self.subTest(cls=cls.__name__):
                self.assertEqual("failure", str(cls("failure")))


if __name__ == "__main__":
    unittest.main()
