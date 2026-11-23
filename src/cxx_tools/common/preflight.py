# -*- coding: utf-8 -*-
"""外部工具探测：存在性、可执行性与 Windows 候选提示。

四个工具都要回答"这个命令在不在"，差别只在错误类型和报错文案。探测原语
与 Windows 上 make/qmake 的候选名提示集中在这里；需要什么工具、缺了算不算
致命，仍由各工具自己的预检决定。

目前 ci 与 audit 已接入；pkg 的预检有大量格式/链接方式相关的专用文案，暂
保留自己的判断（后续按需迁移）。
"""

import os

from . import host
from .errors import ConfigError
from .paths import is_absolute_path


def tool_base_name(name):
    """返回工具名去掉目录和平台可执行后缀后的基名。

    Args:
        name (str): 工具名或路径。

    Returns:
        str: 小写基名。
    """
    base = name or ""
    if host.is_windows():
        # 模拟/跨平台场景下传入的 Windows 路径在 POSIX 上不是分隔符，
        # 先统一成正斜杠再取基名；真实 Windows 上两种写法都正确。
        base = base.replace("\\", "/")
    base = os.path.basename(base).lower()
    suffix = host.exe_suffix()
    if suffix and base.endswith(suffix):
        base = base[:-len(suffix)]
    return base


def find_tool(name):
    """在 PATH 中查找可执行文件。

    Args:
        name (str): 命令名或路径。

    Returns:
        str | None: 找到的路径；找不到时为 None。
    """
    import shutil
    return shutil.which(name)


def missing_tool_message(name, label):
    """构造"工具缺失"的错误文案（含 Windows 候选提示）。

    Windows 上没有统一的 make/qmake，MinGW/Qt/MSVC 环境的工具名各不相同；
    缺的是 make 或 qmake 时补一句"试过哪些候选、怎么显式指定"，避免用户只
    看到 not found 却不知道该装什么或配什么。

    Args:
        name (str): 工具名或绝对路径。
        label (str): 错误信息里的用途说明。

    Returns:
        str: 错误文案。
    """
    message = "{0} not found: {1}".format(label, name)
    base = tool_base_name(name)
    if host.is_windows() and base in host.WINDOWS_MAKE_CANDIDATES:
        message += (
            "; checked {0} in PATH; set [tools] make to an explicit path"
            .format(", ".join(host.WINDOWS_MAKE_CANDIDATES)))
    if host.is_windows() and base in host.WINDOWS_QMAKE_CANDIDATES:
        message += (
            "; checked {0} in PATH; set [tools] qmake to an explicit path"
            .format(", ".join(host.WINDOWS_QMAKE_CANDIDATES)))
    aliases = host.WINDOWS_QMAKE_ALIASES.get(base, ()) if host.is_windows() else ()
    if aliases:
        message += (
            "; Windows alias {0} also not found"
            .format(", ".join(aliases)))
    return message


def require_tool(name, label, error_cls=None):
    """要求工具存在且可执行。

    Args:
        name (str): 可执行文件名或绝对路径。
        label (str): 错误信息里的用途说明。
        error_cls (type | None): 失败时抛出的异常类型；None 表示公共
            ``ConfigError``。

    Returns:
        str: 传入的工具名。

    Raises:
        error_cls: 名称为空，或工具不存在/不可执行。
    """
    error = error_cls or ConfigError
    if not name:
        raise error("{0} is empty".format(label))
    if is_absolute_path(name):
        if not (os.path.isfile(name) and os.access(name, os.X_OK)):
            raise error(missing_tool_message(name, label))
        return name
    if find_tool(name) is None:
        raise error(missing_tool_message(name, label))
    return name
