# -*- coding: utf-8 -*-
"""cxx_tools.pkg 的公开异常类型。"""

from ..common.errors import ConfigError as _ConfigError
from ..common.errors import RunError


__all__ = ["PackError", "ConfigError"]


class PackError(RunError):
    """构建或打包流程无法继续时抛出的异常。"""
    pass


class ConfigError(_ConfigError, PackError):
    """配置、路径或工具缺失导致的配置错误（退出码 2，同时仍是 PackError）。"""
    pass
