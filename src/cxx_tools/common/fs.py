# -*- coding: utf-8 -*-
"""文件系统操作：复制（含符号链接策略）、删除与可执行文件扫描。

四个工具共用；目录创建只在 :mod:`cxx_tools.common.paths` 定义（本模块内部
用 ``paths.ensure_dir``，不转出该名字），平台差异在
:mod:`cxx_tools.common.host`。
"""

import os
import re
import shutil

from . import host, paths


# 共享库/中间产物的文件名：``libfoo.so``、带版本后缀的 ``libfoo.so.1`` /
# ``libfoo.so.1.2.3``，以及静态库与目标文件。共享库通常带可执行位，只按
# ``.so`` 精确后缀判断会漏掉版本化文件名（Linux 上由 ldconfig 生成的
# ``libfoo.so.N`` 很常见），把库当成可执行产物。
_LIBRARY_NAME_RE = re.compile(r"\.(?:so(?:\.\d+)*|a|o|dylib|dll)$")


def _is_library_name(name):
    """判断文件名是否是库或中间产物（不应算作可执行文件）。

    Args:
        name (str): 文件名（不含目录）。

    Returns:
        bool: 是共享库/静态库/目标文件时返回 True。
    """
    return _LIBRARY_NAME_RE.search(name.lower()) is not None


def copy_file(source, destination):
    """复制文件；能在新位置自足解析的相对符号链接保留，其余复制实体。

    只保留"搬过去还能解开"的相对链接。相对链接（`/bin/true -> gnutrue` 这种）
    搬到另一个目录后指向的是新目录里的同名文件，那里通常什么都没有——链接
    悬空，而下游（ldd / readelf / patchelf）会对着不存在的路径报"No such
    file"，报错位置离真正的原因隔了好几层。绝对链接更不能保留：它只指向构建机
    的路径，包到目标机上必然悬空，还会把构建机路径泄漏进产物。这两种情况都
    跟随链接复制实体：包里的文件必须自足，不能指望包外的路径。

    Args:
        source (str): 源文件路径。
        destination (str): 目标文件路径。
    """
    paths.ensure_dir(os.path.dirname(destination))
    if os.path.islink(source):
        target = os.readlink(source)
        # 绝对链接只在构建机上成立，搬进包里会变成指向宿主路径的悬空链接，
        # 同时把构建机路径泄漏进产物。只有相对链接才可能随目录一起搬走。
        if not os.path.isabs(target):
            probe = os.path.join(os.path.dirname(destination), target)
            if os.path.exists(probe):
                if os.path.lexists(destination):
                    os.unlink(destination)
                try:
                    os.symlink(target, destination)
                    return
                except OSError:
                    # Windows 创建符号链接需要管理员权限或开发者模式；
                    # 包不能依赖这个前提，退化为复制实体（语义仍正确）。
                    shutil.copy2(source, destination)
                    return
        # 解开链接：copy2 默认跟随链接，复制到的是实体内容
    shutil.copy2(source, destination)


def copy_tree(source, destination):
    """递归复制目录内容，逐项沿用 :func:`copy_file` 的符号链接策略。

    目录树里的链接与单文件复制必须是同一套判定（相对且可自足才保留，绝对
    链接解引用），``shutil.copytree`` 的 ``symlinks`` 开关表达不了这个策略，
    因此按目录逐项复制。

    Args:
        source (str): 源目录。
        destination (str): 目标目录。
    """
    paths.ensure_dir(destination)
    for name in os.listdir(source):
        child = os.path.join(source, name)
        target = os.path.join(destination, name)
        if os.path.isdir(child) and not os.path.islink(child):
            copy_tree(child, target)
        else:
            copy_file(child, target)


def remove_tree(path):
    """删除文件、符号链接或目录树；不存在时忽略。

    Args:
        path (str): 待删除的路径。
    """
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.unlink(path)


def find_executables(root):
    """递归找出目录下所有可执行文件，按"路径最短优先"排序。

    Builder 找构建产物、Stager 找安装结果，两边要的是同一件事：目录里哪些
    文件是可执行的、且不是库或中间产物。POSIX 上按可执行位判定并排除共享库
    （含带版本后缀的 ``libfoo.so.1``）、静态库与 ``.o``；Windows 上
    ``os.access`` 的 ``X_OK`` 没有 POSIX 语义，改为按 ``.exe`` 扩展名判定。
    排序规则（短路径优先）只有一份。

    Args:
        root (str): 搜索根目录。

    Returns:
        list[str]: 可执行文件路径，路径短的在前。
    """
    windows = host.is_windows()
    found = []
    for base, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(base, name)
            if not os.path.isfile(path):
                continue
            if windows:
                if not name.lower().endswith(".exe"):
                    continue
            else:
                if not os.access(path, os.X_OK):
                    continue
                if _is_library_name(name):
                    continue
            found.append(path)
    found.sort(key=lambda item: (len(item), item))
    return found
