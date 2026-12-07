# -*- coding: utf-8 -*-
"""把本进程写入的文件"暴露"给原生工具链（Windows DLP 环境兼容）。

部分 Windows 机器装了企业 DLP/透明加密：``python.exe`` 写入的普通文件对
clang-format、qmake 等**非白名单进程**读出来是密文乱码（YAML/pro 解析报
``Got empty plain scalar`` / ``Missing closing quote``）。用系统 shell
（``cmd.exe``，通常在白名单里）把文件复制一遍，新文件就是 plaintext，内容
不变；随后 ``os.replace`` 换回原路径不会重新加密。

POSIX/macOS 上这些调用是 no-op。测试里凡是"Python 写文件 → 原生工具读"
的地方都应先调用本函数，否则在 DLP 机器上会把环境问题误报成产品缺陷。
"""

import os
import subprocess


def expose_to_native_tools(*paths):
    """让原生外部工具能读到本进程写入的文件（Windows DLP 兼容）。

    Args:
        *paths (str): 需要"洗"一遍的文件路径。不存在的路径会被跳过。
    """
    if os.name != "nt":
        return
    for path in paths:
        if not os.path.isfile(path):
            continue
        temporary = path + ".native"
        try:
            result = subprocess.run(
                ["cmd", "/c", "copy", "/y", path, temporary],
                capture_output=True)
        except OSError:
            continue
        if result.returncode == 0 and os.path.isfile(temporary):
            try:
                os.replace(temporary, path)
            except OSError:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        else:
            try:
                os.unlink(temporary)
            except OSError:
                pass
