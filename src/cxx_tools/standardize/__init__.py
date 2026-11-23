# -*- coding: utf-8 -*-
"""standardize 的排版与风格实现。

命令行入口在 ``cxx_tools.standardize.cli:main``，配置加载在
``cxx_tools.standardize.config``，异常类型在 ``cxx_tools.standardize.errors``，
其余模块是实现细节。包内模块之间共享的函数和类使用公开名，只在本模块使用的
实现用 ``_`` 前缀——从包外导入下划线名视为越界。
"""

from ..common.errors import ConfigError

__all__ = ["ConfigError"]
