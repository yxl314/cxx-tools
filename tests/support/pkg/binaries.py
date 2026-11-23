# -*- coding: utf-8 -*-
"""平台相关的可执行文件 fixture 与路径期望。

unit/integration 在 POSIX 与 Windows 上都运行：Windows 产品要求预编译入口是
PE，包布局是自包含 staging 根；POSIX 用 ELF 与 install_dir 布局。这里把
"平台差异"集中一处，测试只表达期望语义。
"""

import os

from cxx_tools.common import host
from tests.support.pkg.elf import write_elf
from tests.support.pkg.pe import write_pe


def executable_name(base):
    """返回目标平台的可执行文件名（Windows 补 .exe）。

    Args:
        base (str): 不带扩展名的目标名。

    Returns:
        str: 目标平台文件名。
    """
    if host.is_windows():
        return base + ".exe"
    return base


def default_install_dir(posix="/opt/demo"):
    """返回目标平台合法的安装目录（Windows 包是自包含 staging 根）。

    Args:
        posix (str): POSIX 上使用的安装目录。

    Returns:
        str: Windows 返回空字符串（staging 根），其余返回 posix。
    """
    if host.is_windows():
        return ""
    return posix


def write_binary(path, dynamic=True, imports=()):
    """按目标平台写一个可执行文件 fixture（PE 或 ELF）。

    Args:
        path (str): 目标路径。
        dynamic (bool): ELF 是否带动态段（Windows 无关）。
        imports (iterable[str]): Windows PE 的导入 DLL 列表。

    Returns:
        str: 写入的路径。
    """
    if host.is_windows():
        return write_pe(path, list(imports))
    return write_elf(path, dynamic=dynamic)


def staged_app(stage_root, install_dir, base, dynamic=True):
    """按目标平台布局写一个 staging 里的可执行文件。

    Args:
        stage_root (str): staging 根目录。
        install_dir (str): 目标机安装目录（Windows 传空）。
        base (str): 目标名。
        dynamic (bool): ELF 动态段开关。

    Returns:
        str: 写入的文件路径。
    """
    if host.is_windows():
        path = os.path.join(stage_root, executable_name(base))
    else:
        relative = install_dir.lstrip("/")
        path = (os.path.join(stage_root, relative, base) if relative
                else os.path.join(stage_root, base))
    write_binary(path, dynamic=dynamic)
    return path
