# -*- coding: utf-8 -*-
"""审计模块的进程执行入口（实现在 :mod:`cxx_tools.common.process`）。

这里只保留公开名再导出：审计包里 ``from .process import run_command`` 的
调用方与测试不需要关心实现位置。
"""

from ..common.process import (EXIT_CANNOT_EXECUTE, EXIT_COMMAND_MISSING,
                              EXIT_TIMEOUT, CommandResult, run_command,
                              run_shell_command, which)

__all__ = ["EXIT_CANNOT_EXECUTE", "EXIT_COMMAND_MISSING", "EXIT_TIMEOUT",
           "CommandResult", "run_command", "run_shell_command", "which"]
