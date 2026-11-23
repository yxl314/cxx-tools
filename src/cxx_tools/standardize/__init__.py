# -*- coding: utf-8 -*-
"""standardize 的排版与风格实现。

包的公开接口是入口、配置加载和异常类型（见 ``__all__``）；其余模块是实现
细节。包内模块之间共享的函数和类使用公开名，只在本模块使用的实现用 ``_``
前缀——从包外导入下划线名视为越界。
"""

from ..common.cli import run_main
from .cli import main as _main
from .config import load_config
from ..common.errors import ConfigError
from .errors import StandardizeError


def main(argv=None):
    """运行命令行入口，Ctrl-C 以 130 干净退出。

    Args:
        argv (list[str] | None): 命令行参数；None 表示 ``sys.argv[1:]``。

    Returns:
        int: 进程退出码。
    """
    return run_main(_main, argv, "[cxx-standardize]")


__all__ = ["main", "load_config", "ConfigError", "StandardizeError"]
