# -*- coding: utf-8 -*-
"""支持 ``python -m cxx_tools.ci`` 启动构建/测试流水线。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
