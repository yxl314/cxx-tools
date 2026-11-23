# -*- coding: utf-8 -*-
"""cxx_tools 的构建门禁实现。

包的公开接口只有公共异常类型（见 ``__all__``）；命令行入口在
``cxx_tools.ci.cli:main``，配置加载在 ``cxx_tools.ci.config``，其余模块是
实现细节。包内模块之间共享的函数和类使用公开名，只在本模块使用的实现用
``_`` 前缀——从包外导入下划线名视为越界。
"""

from ..common.errors import ConfigError

__all__ = ["ConfigError"]
