# -*- coding: utf-8 -*-
"""以 ``python -m`` 方式运行工具模块的测试辅助。"""

import subprocess
import sys

from ..bootstrap import subprocess_env


def run_module(args, cwd):
    """运行一个 cxx_tools 模块入口并收集输出。

    Args:
        args (list[str]): ``-m`` 后的模块名与参数。
        cwd (str | Path): 子进程工作目录。

    Returns:
        tuple[int, str, str]: ``(退出码, stdout, stderr)``。
    """
    process = subprocess.Popen(
        [sys.executable, "-m"] + list(args), cwd=str(cwd),
        env=subprocess_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stdout, stderr = process.communicate(timeout=60)
    return (process.returncode,
            (stdout or b"").decode("utf-8", "replace"),
            (stderr or b"").decode("utf-8", "replace"))
