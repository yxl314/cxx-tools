# -*- coding: utf-8 -*-
"""宿主平台替身：替换 ``cxx_tools.common.host.is_windows`` 覆盖两条分支。

产品代码通过 ``host.is_windows()`` 分叉；测试用本模块的上下文管理器临时
替换该函数，退出时（含异常路径）恢复，避免进程级状态泄漏到其它用例。
"""

import contextlib

from cxx_tools.common import host


@contextlib.contextmanager
def fake_host(windows=False, macos=False):
    """临时把平台判定替换为指定值。

    ``fake_host(False)`` 在 macOS 上模拟的是 Linux 风格的 POSIX 分支，而不是
    macOS 分支：大量 ELF/GLIBC 用例明确测的是 POSIX ELF 语义，不能因为宿主
    是 Darwin 就切到 Mach-O。

    Args:
        windows (bool): True 模拟 Windows。
        macos (bool): True 模拟 macOS；``windows=True`` 时强制为 False。

    Yields:
        None: 上下文内平台判定返回指定值。
    """
    original_windows = host.is_windows
    original_macos = host.is_macos
    original_linux = host.is_linux
    host.is_windows = lambda: bool(windows)
    host.is_macos = lambda: bool(macos) and not windows
    host.is_linux = lambda: not windows and not macos
    try:
        yield
    finally:
        host.is_windows = original_windows
        host.is_macos = original_macos
        host.is_linux = original_linux


def use_linux_host(case):
    """在 macOS 上让当前用例跑 Linux 的 POSIX 分支。

    通用 ELF/GLIBC 用例在 macOS 上仍要验证 Linux 语义；Linux 本身与
    Windows 保持真实宿主，不切换分支。

    Args:
        case (unittest.TestCase): 当前用例；用于登记上下文清理。
    """
    if not host.is_macos():
        return
    manager = fake_host(False)
    manager.__enter__()
    case.addCleanup(manager.__exit__, None, None, None)
