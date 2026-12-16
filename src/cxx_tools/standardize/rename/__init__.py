# -*- coding: utf-8 -*-
"""命名规范化（改名）流水线。

按项目 ``.clang-tidy`` 的 ``readability-identifier-naming`` 口径修复命名
违规：每个 TU 只读导出 fix-it，全树合并后一次性应用，再用重检、幂等与
编译判卷；失败时只回滚本次实际写过的文件。

公开入口只有 :func:`run`，由 ``cxx-standardize --rename`` 调用。
"""

from .driver import run

__all__ = ["run"]
