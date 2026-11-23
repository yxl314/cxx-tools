# -*- coding: utf-8 -*-
"""standardize 的运行期异常。

配置错误统一用 :class:`cxx_tools.common.errors.ConfigError`（四个工具同一
类型）；这里只保留"配置没问题、按它跑起来失败"的流水线异常。
"""

from ..common.errors import RunError


class StandardizeError(RunError):
    """流水线无法继续时抛出的异常（配置常见 ``ConfigError``）。"""
    pass
