# -*- coding: utf-8 -*-
"""错误模型的单元测试。

统一后的模型只有一层：``ToolError`` 基类下分 ``ConfigError``（配置/用法）
与 ``RunError``（运行期失败）；各工具只保留领域内的运行期异常名
（BuildError / StageError / StandardizeError / PackError）。退出码由各 CLI
的 except 分支显式映射，不挂在异常类上。
"""

from pathlib import Path
import sys
import unittest


from cxx_tools.audit.errors import BuildError
from cxx_tools.ci.errors import StageError
from cxx_tools.common import errors as common_errors
from cxx_tools.pkg.errors import PackError
from cxx_tools.standardize.errors import StandardizeError


class TestErrorModel(unittest.TestCase):
    """公共基类、退出码映射与领域异常名。"""

    def test_base_classes(self):
        self.assertTrue(issubclass(common_errors.ConfigError,
                                   common_errors.ToolError))
        self.assertTrue(issubclass(common_errors.RunError,
                                   common_errors.ToolError))

    def test_domain_run_errors_share_base(self):
        for cls in (BuildError, StageError, StandardizeError, PackError):
            with self.subTest(cls=cls.__name__):
                self.assertTrue(issubclass(cls, common_errors.RunError))

    def test_domain_errors_are_distinct_types(self):
        classes = [BuildError, StageError, StandardizeError, PackError,
                   common_errors.ConfigError]
        self.assertEqual(len(classes), len({id(cls) for cls in classes}))

    def test_messages_are_preserved(self):
        for cls in (BuildError, StageError, StandardizeError, PackError,
                    common_errors.ConfigError):
            with self.subTest(cls=cls.__name__):
                self.assertEqual("failure", str(cls("failure")))

    def test_tools_export_config_error_from_common(self):
        from cxx_tools.pkg import ConfigError as pkg_config_error
        from cxx_tools.ci import ConfigError as ci_config_error
        self.assertIs(common_errors.ConfigError, pkg_config_error)
        self.assertIs(common_errors.ConfigError, ci_config_error)


if __name__ == "__main__":
    unittest.main()
