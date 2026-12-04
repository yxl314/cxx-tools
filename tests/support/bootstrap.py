# -*- coding: utf-8 -*-
"""测试启动支持：把仓库根与 ``src`` 加入 ``sys.path``。

``tests`` 包被导入时自动调用 :func:`setup`，所以测试模块不需要在头部重复
"推导仓库根、安装路径、调 setup"的样板；需要仓库根路径时从本模块
import ``REPO_ROOT``。
"""

import os
import sys
import tempfile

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
    if sys.platform == "darwin":
        # macOS 的 /var 是 /private/var 的符号链接；临时目录默认给出 /var/...，
        # 与被测代码 realpath 后的 /private/var/... 混用会让测试测到假差异。
        # 测试统一使用真实临时目录，生产侧的路径解析也走 realpath。
        tempfile.tempdir = os.path.realpath(tempfile.gettempdir())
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
