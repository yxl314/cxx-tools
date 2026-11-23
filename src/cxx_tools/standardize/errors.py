# -*- coding: utf-8 -*-
"""standardize 的配置和运行错误。"""

from ..common.errors import RunError


class StandardizeError(RunError):
    """配置非法或流水线无法继续时抛出的异常。"""
    pass
