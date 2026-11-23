# -*- coding: utf-8 -*-
"""standardize 流水线中的头文件内部步骤实现。

``order_header_sections`` 与 ``align_comments`` 是 standardize 内部的固定
步骤，不是可配置插件，也没有注册表：前者重排类成员区，后者随后对齐注释。
整个包只在 ``[standardize].header_steps = true`` 且 ``format = true`` 时由
流水线在 clang-format 之后调用，且 ``align_comments`` 必须是最后一步（其后
不再运行 formatter）。
"""
