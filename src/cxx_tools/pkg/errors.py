# -*- coding: utf-8 -*-
"""cxx_tools.pkg 的公开异常类型。"""


__all__ = ["PackError", "ConfigError"]


class PackError(Exception):
    """构建或打包流程无法继续时抛出的异常。"""
    pass


class ConfigError(PackError):
    """配置、路径或工具缺失导致的配置错误。"""
    pass
