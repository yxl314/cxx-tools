# -*- coding: utf-8 -*-
"""pkg 的外部命令执行端口。

:class:`CommandPort` 是 pkg 唯一的子进程出口：由
:class:`~cxx_tools.pkg.core.Packager` 创建一次，沿构建、暂存、依赖收集、
Qt 部署与包格式的调用链显式传入。需要换执行策略（测试替身、只记录不执行）
时传一个实现 ``run`` 的对象即可，不需要替换任何模块的全局名字。

与 :mod:`cxx_tools.common.process` 的唯一差别是错误类型：pkg 要求命令失败/
无法启动收敛为 :class:`cxx_tools.pkg.errors.PackError`，调用方不必再包一层
try。日志设施直接用 :mod:`cxx_tools.common.log`，本模块不转导出任何日志名。
"""

import os
import sys

from ...common import host
from ...common.log import is_quiet, log, write_log, write_stream
from ...common.process import run_capture
from ..errors import PackError


class CommandPort(object):
    """实际执行外部命令的端口：子进程、进度日志与错误翻译。"""

    def run(self, command, cwd=None, env=None, check=True):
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
