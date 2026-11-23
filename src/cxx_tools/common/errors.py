# -*- coding: utf-8 -*-
"""错误类型基类：把"配置错误"与"运行期失败"分开。

四个工具各自保留领域内的异常名（audit 的 BuildError、ci 的 StageError、
standardize 的 StandardizeError、pkg 的 PackError），但公共基类与退出码
映射只有这一份：CLI 只需 ``except ToolError`` 并按 ``exit_code`` 返回。
"""


class ToolError(Exception):
    """工具错误的公共基类。

    Attributes:
        exit_code (int): 该错误对应的进程退出码（缺省 1 = 执行期失败）。
    """

    exit_code = 1


class ConfigError(ToolError):
    """配置/用法错误：退出码 2。"""

    exit_code = 2


class RunError(ToolError):
    """执行期失败：退出码 1。"""

    exit_code = 1
