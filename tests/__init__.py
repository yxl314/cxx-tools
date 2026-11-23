# -*- coding: utf-8 -*-
"""cxx-tools 测试包。

导入本包即完成测试运行环境安装（仓库根与 ``src`` 进 ``sys.path``）；测试模块
只 import 自己用到的东西，不再各自复制"推导仓库根 + 安装路径 + 调 setup"的
启动样板。需要仓库根路径的用例直接 ``from tests.support.bootstrap import
PROJECT_ROOT``。
"""

from tests.support.bootstrap import setup as _setup

_setup()
