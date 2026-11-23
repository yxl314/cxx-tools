# -*- coding: utf-8 -*-
"""外部工具缺失时的 blocked 语义。

测试约定：工具/产物缺失记 blocked，不能记通过，也不能用 skip 掩盖。
``needs_tool`` 包装的用例在工具缺失时以 ``BLOCKED`` 断言失败，测试入口
``tests/run.py`` 把这类 failure 单独计数（blocked=N）并返回 3；真实
failure/error 仍返回 1。
"""

import functools
import shutil


def require_tool(name):
    """确认外部工具存在；缺失时以 BLOCKED 失败上报。

    Args:
        name (str): 可执行文件名。

    Raises:
        AssertionError: 工具不在 PATH 中。
    """
    if shutil.which(name) is None:
        raise AssertionError(
            "BLOCKED: required tool not found: {0}"
            "（该环境无法验证此用例，不记为通过）".format(name))


def needs_tool(name):
    """装饰器：工具缺失时用例失败（blocked）。

    Args:
        name (str): 可执行文件名。

    Returns:
        callable: 包装后的用例函数。
    """
    def decorator(func):
        """包装单个用例函数。"""
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            """先检查工具，再执行用例。"""
            require_tool(name)
            return func(*args, **kwargs)
        return wrapper
    return decorator


def needs_any_tool(*names):
    """装饰器：任一工具存在即可运行，全部缺失时 blocked。

    Args:
        *names (str): 可执行文件名列表。

    Returns:
        callable: 包装后的用例函数。
    """
    def decorator(func):
        """包装单个用例函数。"""
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            """检查候选工具，全部缺失时失败。"""
            if not any(shutil.which(name) for name in names):
                raise AssertionError(
                    "BLOCKED: none of required tools found: {0}"
                    "（该环境无法验证此用例，不记为通过）".format(
                        ", ".join(names)))
            return func(*args, **kwargs)
        return wrapper
    return decorator
