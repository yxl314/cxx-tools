# -*- coding: utf-8 -*-
"""pkg 的运行期异常。

配置错误统一用 :class:`cxx_tools.common.errors.ConfigError`；这里只保留
构建/打包流程的运行期失败。
"""

from ..common.errors import RunError


__all__ = ["PackError"]


class PackError(RunError):
    """构建或打包流程无法继续时抛出的异常。"""
    pass
