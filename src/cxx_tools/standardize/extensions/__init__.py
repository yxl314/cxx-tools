# -*- coding: utf-8 -*-
"""cxx-standardize 的内置扩展流程。"""

from .align_comments import (transform as align_comments,
                             transform_with_stats as align_comment_stats)
from .order_header_sections import (transform as order_header_sections,
                                    transform_with_stats as order_header_stats)


# 内置扩展只处理头文件。每个条目包含纯文本变换函数和流水线元数据。
BUILTIN_EXTENSIONS = {
    "order_header_sections": {
        "transform": order_header_sections,
        "stats_transform": order_header_stats,
        "suffixes": (".h", ".hpp"),
        "needs_format_after": True,
        "must_be_last": False,
        "options": {},
    },
    "align_comments": {
        "transform": align_comments,
        "suffixes": (".h", ".hpp"),
        "needs_format_after": False,
        "must_be_last": True,
        "stats_transform": align_comment_stats,
        "options": {
            "tab_width": {"default": 4, "type": "int", "min": 1},
            "use_tabs": {"default": False, "type": "bool"},
        },
    },
}


def is_header(path):
    """判断路径是否属于内置扩展处理的头文件。"""
    return path.lower().endswith((".h", ".hpp"))
