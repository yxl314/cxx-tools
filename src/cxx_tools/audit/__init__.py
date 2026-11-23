# -*- coding: utf-8 -*-
"""cxx-tools 的 audit 模块：兼容性/静态/动态审计。

公开入口是 :mod:`cxx_tools.audit.cli` 的 ``main``（`cxx-audit` 控制台脚本），
配置、检查与报告实现都在子模块里。
"""

from ..common.errors import ConfigError

__all__ = ["ConfigError"]
