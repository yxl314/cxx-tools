# -*- coding: utf-8 -*-
"""测试专用支持代码。

这里放只在测试里使用、不属于工具运行期的辅助实现，避免把测试依赖混进
``cxx_tools`` 包。``bootstrap`` 负责 ``sys.path`` 安装与子进程 ``PYTHONPATH``；
按模块再分子目录：``audit`` / ``ci`` / ``pkg``。
"""
