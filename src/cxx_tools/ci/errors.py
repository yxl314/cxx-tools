# -*- coding: utf-8 -*-
"""CI 运行期异常。

配置错误统一用 :class:`cxx_tools.common.errors.ConfigError`；这里只保留
"配置没问题、按它跑起来失败"的阶段错误。
"""

from ..common.errors import RunError


__all__ = ["StageError"]


class StageError(RunError):
    """阶段运行期失败。

    与配置错误分列是有意义的：配置错误意味着"这份配置本身不能用"，运行期
    失败意味着"配置没问题，但按它跑起来失败了"。两者对应不同的退出码。
    """
