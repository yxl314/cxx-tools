# -*- coding: utf-8 -*-
"""平台判定相关的测试辅助。"""

import sys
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
