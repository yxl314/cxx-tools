# -*- coding: utf-8 -*-
"""路径解析与边界判断：两个工具共享的基础件。"""

import os


def is_abs_path(value):
    """判断路径是否为绝对路径（兼容 Python 3.13+ 的 Windows 语义）。

    CPython 3.13 起 ``ntpath.isabs()`` 不再把单分隔符开头的 rooted path
    （``\\foo``、``/foo``）视为绝对路径；但这类路径在 Windows 上的实际语义
    仍是"从当前驱动器根开始"，按相对路径拼接会解析到错误位置。Windows 上
    额外把 ``/``、``\\`` 开头视为绝对；POSIX 上反斜杠是合法文件名字符，
    保持 ``os.path.isabs()`` 的原始语义，不把 ``\\foo`` 当绝对路径。

    Args:
        value (str): 待检查的路径。

    Returns:
        bool: 绝对路径（含 Windows 的 rooted path）返回 True。
    """
    if os.path.isabs(value):
        return True
    return os.name == "nt" and value.startswith(("/", "\\"))


def resolve(base, value):
    """把配置中的路径解析为绝对路径。

    Args:
        base (str): 作为基准的目录。
        value (str): 配置中的路径值。

    Returns:
        str: 绝对路径。
    """
    if is_abs_path(value):
        return os.path.abspath(value)
    return os.path.abspath(os.path.join(base, value))


def is_within(root, path):
    """判断路径是否位于根目录内（包含根目录本身）。

    Args:
        root (str): 根目录。
        path (str): 待检查路径。

    Returns:
        bool: path 在 root 内或等于 root 时返回 True。
    """
    root = os.path.abspath(root)
    path = os.path.abspath(path)
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return False
    if is_abs_path(rel):
        return False
    return rel == os.curdir or not (
        rel == os.pardir or rel.startswith(os.pardir + os.sep))


def is_within_real(root, path):
    """判断路径解析符号链接后是否仍位于根目录真实路径内。

    ``is_within`` 只比较 abspath：项目内一个指向项目外的符号链接会让校验
    通过，但写文件/删除目录实际发生在项目外。写、删类边界检查需要先解析
    ``realpath`` 再比较。项目内合法的符号链接（解析后仍在项目内）不受影响；
    path 不存在时也按已存在父目录解析，可安全用于"即将创建的文件"。

    Args:
        root (str): 根目录。
        path (str): 待检查路径。

    Returns:
        bool: 解析符号链接后位于根内（含根本身）时返回 True。
    """
    try:
        root_real = os.path.realpath(root)
        path_real = os.path.realpath(path)
    except OSError:
        return False
    return is_within(root_real, path_real)


def same_path(left, right):
    """判断两个路径是否等价。

    Args:
        left (str): 第一个路径。
        right (str): 第二个路径。

    Returns:
        bool: 规范化大小写后相同返回 True。
    """
    return os.path.normcase(left) == os.path.normcase(right)
