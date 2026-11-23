# -*- coding: utf-8 -*-
"""cxx_tools.pkg 的稳定公开 API。

这里只导出配置、打包门面和公开异常；具体实现位于内部子包。
"""

from cxx_tools import __version__

from ..common.log import configure as _configure_log

from .config.reader import Config
from .core import Packager
from ..common.errors import ConfigError
from .errors import PackError

# 日志前缀是 pkg 的身份，只在包入口配置一次。
_configure_log("[cxx-pkg]")

__all__ = ["Config", "ConfigError", "Packager", "PackError", "__version__"]
