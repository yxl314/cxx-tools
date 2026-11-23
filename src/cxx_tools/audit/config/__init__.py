# -*- coding: utf-8 -*-
"""配置：模型、解析与校验。

对外暴露 ``Config`` 与 ``load_config``；路径可用性校验在
:mod:`cxx_tools.audit.config.validate`，由各检查的 ``validate`` 和 ``preflight``
按需调用。
"""

from .model import Config
from .parse import load_config

__all__ = ["Config", "load_config"]
