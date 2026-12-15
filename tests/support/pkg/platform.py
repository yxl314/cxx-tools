# -*- coding: utf-8 -*-
"""平台判定与平台能力探测相关的测试辅助。"""

import functools
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from cxx_tools.common import host


def posix_only(reason):
    """把用例限制在 POSIX 宿主（Windows 上跳过并说明原因）。

    Args:
        reason (str): 跳过原因，用来解释该用例依赖的 POSIX 语义。

    Returns:
        callable: unittest 跳过装饰器。
    """
    return unittest.skipIf(host.is_windows(), "POSIX only: " + reason)


def linux_only(reason):
    """把用例限制在 Linux 宿主（其他平台跳过并说明原因）。

    Args:
        reason (str): 跳过原因，用来说明该用例依赖的 Linux 工具/格式。

    Returns:
        callable: unittest 跳过装饰器。
    """
    return unittest.skipUnless(
        sys.platform.startswith("linux"), "Linux only: " + reason)


def macos_only(reason):
    """把用例限制在 macOS 宿主。

    Args:
        reason (str): 跳过原因。

    Returns:
        callable: unittest 跳过装饰器。
    """
    return unittest.skipUnless(
        sys.platform == "darwin", "macOS only: " + reason)


def windows_only(reason):
    """把用例限制在 Windows 宿主（POSIX 上跳过并说明原因）。

    Args:
        reason (str): 跳过原因，用来解释该用例依赖的 Windows 语义。

    Returns:
        callable: unittest 跳过装饰器。
    """
    return unittest.skipIf(not host.is_windows(), "Windows only: " + reason)


@functools.lru_cache(maxsize=1)
def symlinks_supported():
    """探测当前用户能否在临时目录里创建符号链接（结果缓存）。

    Windows 上创建符号链接需要管理员权限或「开发者模式」：未开启时
    ``os.symlink`` 抛 ``OSError``（例如 WinError 1314「客户端没有所需的
    特权」、WinError 4392「重分析点缓冲区中的数据无效」）。这类平台能力
    探测必须是"先试一次"，只看 ``host.is_windows()`` 会把开了开发者模式的
    Windows 也误跳过。

    Returns:
        bool: 能创建并解析符号链接时返回 True。
    """
    directory = tempfile.mkdtemp(prefix="cxx-pkg-symlink-probe-")
    try:
        target = os.path.join(directory, "target.txt")
        with open(target, "w", encoding="utf-8") as stream:
            stream.write("probe")
        link = os.path.join(directory, "link.txt")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            return False
        return os.path.islink(link) and os.path.isfile(link)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def requires_symlinks(reason):
    """把用例限制在能创建符号链接的宿主（Windows 无权限/未开开发者模式时跳过）。

    与 :func:`posix_only` 的区别：POSIX 语义用例用 ``posix_only``；只依赖
    "能建链接"这一平台能力的用例（例如用合成 Mach-O 字节验证 macOS
    framework 语义）在 POSIX 与开了开发者模式的 Windows 上都应该跑，因此
    按真实能力探测后跳过而不是按平台名跳过。

    Args:
        reason (str): 跳过原因，用来说明该用例依赖的符号链接语义。

    Returns:
        callable: unittest 跳过装饰器。
    """
    return unittest.skipUnless(
        symlinks_supported(),
        "symlinks unavailable (Windows requires administrator privileges or "
        "Developer Mode): " + reason)


def make_junction(link, target):
    """在 Windows 上用 ``mklink /J`` 创建一个 directory junction。

    junction（挂载点重解析）不需要管理员权限或开发者模式，普通用户即可
    创建，因此能在 Windows 宿主上真实覆盖"目录链接不递归"的用例；其它平台
    没有该语义，调用方应先用 :func:`windows_only` 跳过。

    Args:
        link (str): 要创建的 junction 路径（必须不存在）。
        target (str): 指向的已存在目录。

    Returns:
        bool: 创建成功且可当目录访问时返回 True；``cmd`` 不可用或创建失败
            时返回 False（调用方可按 skipTest 处理）。
    """
    comspec = os.environ.get("COMSPEC") or "cmd.exe"
    try:
        result = subprocess.run(
            [comspec, "/d", "/c", "mklink", "/J", link, target],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError:
        return False
    return result.returncode == 0 and os.path.isdir(link)
