# -*- coding: utf-8 -*-
"""cxx_tools 的构建门禁实现。

命令行入口在 ``cxx_tools.ci.cli:main``，配置加载在
``cxx_tools.ci.config``；包本身不 re-export 公共异常，调用方直接从
``cxx_tools.common.errors`` 导入。其余模块是实现细节。包内模块之间共享
的函数和类默认使用公开名；只在包内或测试里复用的内部实现仍用 ``_``
前缀——从包外业务代码导入下划线名视为越界。
"""
