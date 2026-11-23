# -*- coding: utf-8 -*-
"""cxx_tools 的构建门禁实现。

包的公开接口是入口、配置加载和异常类型（见 ``__all__``）；其余模块是实现
细节。包内模块之间共享的函数和类使用公开名，只在本模块使用的实现用 ``_``
前缀——从包外导入下划线名视为越界。
"""

import sys

from ..common.exit_codes import EXIT_INTERRUPTED
from ..common import host
from .cli import main as _main
from .config import load_config
from .errors import ConfigError, StageError


def main(argv=None):
    """运行命令行入口，Ctrl-C 以 130 干净退出。

    Args:
        argv (list[str] | None): 命令行参数；None 表示 ``sys.argv[1:]``。

    Returns:
        int: 进程退出码。
    """
    # Windows 重定向输出时把 stdio 切到 UTF-8：门禁日志里的中文提示不能
    # 因为本机代码页编码不了而让入口以 traceback 结束。
    host.configure_stdio()
    try:
        return _main(argv)
    except KeyboardInterrupt:
        sys.stdout.write("\n[cxx-ci] interrupted\n")
        return EXIT_INTERRUPTED


__all__ = ["main", "load_config", "ConfigError", "StageError"]
