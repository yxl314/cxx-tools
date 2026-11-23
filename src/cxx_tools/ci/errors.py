# -*- coding: utf-8 -*-
"""CI 配置和路径错误。"""

from ..common.errors import ConfigError
from ..common.errors import RunError


__all__ = ["ConfigError", "StageError"]


class StageError(RunError):
    """阶段运行期失败。

    与 ``ConfigError`` 分列是有意义的：配置错误意味着"这份配置本身不能用"，
    运行期失败意味着"配置没问题，但按它跑起来失败了"（构建目录建不出来、
    测试工作目录不存在、构建没产出测试程序）。两者对应不同的退出码，CI 需要
    据此判断该改配置还是该查代码。
    """
