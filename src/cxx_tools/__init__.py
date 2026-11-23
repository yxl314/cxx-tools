# -*- coding: utf-8 -*-
"""cxx-tools：C++/Qt 项目工具集（audit / ci / standardize / pkg）。

单发行包、四个入口命令；公共基础设施在 :mod:`cxx_tools.common`，四个工具
包之间不互相导入。版本号只在这里定义，打包与各入口的 ``--version`` 都读它。
"""

__version__ = "1.0.0"

__all__ = ["__version__"]
