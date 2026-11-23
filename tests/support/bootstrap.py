# -*- coding: utf-8 -*-
"""测试启动支持：把仓库根与 ``src`` 加入 ``sys.path``。

各测试模块只在头部保留"推导仓库根、导入本模块、调用 :func:`setup`"的最少
步骤；仓库根与 ``src`` 的路径安装以及子进程的 ``PYTHONPATH`` 注入集中在这里，
避免每个测试文件各复制一份启动逻辑。
"""

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))
SRC_DIR = os.path.join(REPO_ROOT, "src")


def setup():
    """安装测试运行环境。

    把仓库根目录和 ``src`` 加入 ``sys.path``，使 ``tests`` 与被测包均可导入。

    Returns:
        str: 仓库根目录的绝对路径。
    """
    for path in (REPO_ROOT, SRC_DIR):
        if path not in sys.path:
            sys.path.insert(0, path)
    return REPO_ROOT


def subprocess_env(base=None):
    """返回带 ``src`` 的 ``PYTHONPATH`` 的环境副本。

    子进程在临时目录里运行时需要能找到源码树里的包；显式传入 ``PYTHONPATH``
    比依赖当前工作目录可靠。

    Args:
        base (dict | None): 基础环境；None 表示 ``os.environ`` 的副本。

    Returns:
        dict: 可直接传给 :class:`subprocess.Popen` 的环境。
    """
    env = dict(os.environ if base is None else base)
    old = env.get("PYTHONPATH")
    env["PYTHONPATH"] = SRC_DIR if not old else SRC_DIR + os.pathsep + old
    return env
