# -*- coding: utf-8 -*-
"""跨工具共用的纯文本处理：带省略号的截断。

audit 的检查摘要与 pkg 的 rpm Summary 都要求"一行最多 N 个字符，超长时以
``...`` 结尾"。三处各自写 ``text[:N-3] + "..."`` 时，"省略号占几个字符"是
隐含约定，改动其中之一就会让各工具的摘要长度口径漂移；这里只保留一份实现。
"""

# 截断标记。占位数由长度自动计入，避免散落的魔法数。
ELLIPSIS = "..."


def truncate(text, limit, *, ellipsis=ELLIPSIS, rstrip=False):
    """把文本截断到 ``limit`` 个字符以内（含省略号）。

    Args:
        text (str): 原始文本。
        limit (int): 输出允许的最大字符数；省略号本身计入预算。
        ellipsis (str): 截断标记。
        rstrip (bool): 截断后是否先去掉尾部空白再拼省略号；为 True 时
            避免出现 ``"foo ..."`` 这类带尾随空格的摘要。

    Returns:
        str: 未超限时原样返回；否则截到 ``limit - len(ellipsis)`` 个字符
        再拼省略号。

    Raises:
        ValueError: ``limit`` 小于省略号长度，预算内无法表示截断。
    """
    if len(text) <= limit:
        return text
    budget = limit - len(ellipsis)
    if budget < 0:
        raise ValueError(
            "limit {0} is shorter than the ellipsis {1!r}".format(
                limit, ellipsis))
    kept = text[:budget]
    if rstrip:
        kept = kept.rstrip()
    return kept + ellipsis
