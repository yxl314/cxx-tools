# -*- coding: utf-8 -*-
"""pkg 的子进程与日志适配层。

日志设施（``--quiet`` / ``--log-file`` / 结果行）在
:mod:`cxx_tools.common.log`，进程执行在 :mod:`cxx_tools.common.process`；
这里只保留 pkg 特有的错误类型与输出编排。
"""

import os
import sys

from ...common import host
from ...common.log import (close_log_file, configure, emit, error, is_quiet, warn,
                           log, set_log_file, set_quiet, write_log,
                           write_stream)
from ...common.process import run_capture, split_args
from ...common.errors import ConfigError
from ..errors import PackError


configure("[cxx-pkg]")


def run(command, cwd=None, env=None, check=True):
    """运行子进程并输出合并后的 stdout/stderr。

    Args:
        command (list[str]): 要执行的命令及参数。
        cwd (str): 子进程工作目录。
        env (dict): 需要覆盖的环境变量。
        check (bool): 非零返回码是否抛出异常。

    Returns:
        tuple[int, str]: 返回码和合并后的输出文本。

    Raises:
        PackError: 无法启动子进程，或返回码非零且 check=True。
    """
    if not is_quiet():
        log("run: %s" % " ".join(command))
    merged_env = host.merge_env(os.environ, env or {})
    try:
        returncode, output = run_capture(command, cwd=cwd, env=merged_env)
    except OSError as exc:
        write_log("cannot execute %s: %s\n" % (command[0], exc))
        raise PackError("cannot execute %s: %s" % (command[0], exc))
    if output:
        write_log(output)
        if not output.endswith("\n"):
            write_log("\n")
    if output and not is_quiet():
        for line in output.splitlines():
            if line.strip():
                write_stream(sys.stdout, "    %s\n" % line)
        sys.stdout.flush()
    if check and returncode != 0:
        write_log("command failed (%s): %s\n" % (
            returncode, " ".join(command)))
        raise PackError("command failed (%s): %s" % (
            returncode, " ".join(command)))
    return returncode, output
