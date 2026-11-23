# -*- coding: utf-8 -*-
"""宿主平台判定。

平台分叉集中在这里：其余模块通过 :func:`is_windows` 判断当前解释器运行在
Windows 还是 POSIX 上，测试可以替换该函数来覆盖两条分支。本模块只依赖标准
库，工具要求的 Python 3.8+ 均可运行。
"""

import os


def is_windows():
    """判断当前解释器是否运行在 Windows 上。

    Returns:
        bool: Windows 返回 True，POSIX 返回 False。
    """
    return os.name == "nt"
