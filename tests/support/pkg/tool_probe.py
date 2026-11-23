# -*- coding: utf-8 -*-
"""探针用的真实工具调用：只在 tests/probes 里使用。

最小探针只验证"工具存在且能被最小调用"，不验证外部工具的业务结果；
统一带超时的 communicate，避免探针卡死。
"""

import subprocess


def run_tool(command, timeout=60, cwd=None):
    """运行一个真实工具并返回 (退出码, 合并输出)。

    Args:
        command (list[str]): 命令与参数。
        timeout (int): 等待秒数；超时后杀掉子进程并抛 AssertionError。
        cwd (str): 工作目录。

    Returns:
        tuple[int, str]: 退出码与 stdout+stderr 文本。

    Raises:
        AssertionError: 工具在超时内未结束。
    """
    process = subprocess.Popen(
        command, cwd=cwd, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, universal_newlines=True)
    try:
        output, _error = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate(timeout=10)
        raise AssertionError(
            "tool probe timed out after %ss: %s" % (timeout, command[0]))
    return process.returncode, output or ""
