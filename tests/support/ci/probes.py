# -*- coding: utf-8 -*-
"""外部工具最小探针：只验证工具能启动，不验证其业务结果。"""

import subprocess


def run_probe(tool, args):
    """启动一个外部工具并返回退出码。

    Args:
        tool (str): 可执行文件名或路径。
        args (list[str]): 工具参数。

    Returns:
        int: 子进程退出码。

    Raises:
        subprocess.TimeoutExpired: 工具在 60 秒内没有结束。
    """
    process = subprocess.Popen(
        [tool] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process.communicate(timeout=60)
    return process.returncode
