# -*- coding: utf-8 -*-
"""standardize 固定流水线中的头文件内部步骤实现。

``order_header_sections`` 与 ``align_comments`` 是 standardize 内部的固定
步骤，不是可配置插件：前者在 clang-format 之后重排类成员区，后者随后对齐
注释。这里只放两个步骤的纯文本实现与共享文本工具，没有注册表。
"""
