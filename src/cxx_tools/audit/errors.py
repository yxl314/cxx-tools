# -*- coding: utf-8 -*-
"""本工具的错误类型。

异常类型集中在这里，而不是散在抛出它的模块里：调用方只需要一个稳定的
异常类型，不必为了 ``except`` 去 import 某个实现模块。公共基类与退出码
映射在 :mod:`cxx_tools.common.errors`。
"""

from ..common.errors import ConfigError as _ConfigError
from ..common.errors import RunError


class ConfigError(_ConfigError, ValueError):
    """配置未知键、类型或范围非法时抛出（同时是 ValueError）。"""


class BuildError(RunError, RuntimeError):
    """构建流程无法继续时抛出（同时是 RuntimeError）。"""
