# -*- coding: utf-8 -*-
"""宿主平台替身：替换 ``cxx_tools.common.host.is_windows`` 覆盖两条分支。

产品代码通过 ``host.is_windows()`` 分叉；测试用本模块的上下文管理器临时
替换该函数，退出时（含异常路径）恢复，避免进程级状态泄漏到其它用例。
"""

import contextlib

from cxx_tools.common import host


@contextlib.contextmanager
def fake_host(windows=False):
    """临时把 ``host.is_windows`` 替换为指定值。

    Args:
        windows (bool): True 模拟 Windows，False 模拟 POSIX。

    Yields:
        None: 上下文内所有 ``host.is_windows()`` 调用返回 ``windows``。
    """
    original = host.is_windows
    host.is_windows = lambda: bool(windows)
    try:
        yield
    finally:
        host.is_windows = original
