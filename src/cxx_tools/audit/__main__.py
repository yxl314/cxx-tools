# -*- coding: utf-8 -*-
"""支持 ``python -m cxx_tools.audit`` 启动命令行。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
