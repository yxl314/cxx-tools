# -*- coding: utf-8 -*-
"""审计模块的运行期异常。

配置错误统一用 :class:`cxx_tools.common.errors.ConfigError`（四个工具同一
类型）；这里只保留审计特有的"构建失败"。
"""

from ..common.errors import RunError


class BuildError(RunError):
    """构建流程无法继续时抛出。"""
