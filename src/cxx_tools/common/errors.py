# -*- coding: utf-8 -*-
"""错误类型基类：把"配置错误"与"运行期失败"分开。

四个工具各自保留领域内的异常名（audit 的 BuildError、ci 的 StageError、
standardize 的 StandardizeError、pkg 的 PackError），公共基类只有这一份。
退出码由各工具 CLI 在自己的 ``except`` 分支里显式映射（配置/用法错误 2、
运行期失败按各工具退出码文档为 1 或 2、用户中断 130）——不挂在异常类上，
避免"属性说 1、CLI 返回 2"这种误导性的名义契约。
"""


class ToolError(Exception):
    """工具错误的公共基类。"""


class ConfigError(ToolError):
    """配置/用法错误：CLI 映射为退出码 2。"""


class RunError(ToolError):
    """执行期失败：退出码由各工具 CLI 映射（ci/pkg 为 1，audit/standardize 为 2）。"""
