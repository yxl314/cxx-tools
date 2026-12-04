# -*- coding: utf-8 -*-
"""外部工具命令探测。

四个工具包都需要"按候选顺序在 PATH 中找可执行文件"。这里提供探测原语：
找到就返回 ``shutil.which`` 解析出的路径，找不到返回 None；需要"全部缺失
即失败"的调用方用 :func:`require_tool_candidates`，异常类型仍由调用方决定，
公共层不定义业务异常。
"""

from shutil import which


def resolve_tool(candidates, what="tool"):
    """按候选顺序探测 PATH，返回第一个命中的可执行文件路径。

    字符串按单元素列表处理，与配置层"字符串等价于单元素列表"的约定
    一致；``None``、空列表或所有候选都不在 PATH 中时返回 None。探测只做
    存在性判断，不打印提示，也不决定失败时抛哪种异常——调用方可以据此
    保留自己的异常类型和错误文案（含已试候选）。

    Args:
        candidates (str | Iterable[str] | None): 候选命令名或路径，按优先级
            排列；字符串按单元素列表处理。
        what (str): 调用方工具名，仅用于非法候选类型的错误提示。

    Returns:
        str | None: 第一个命中的可执行文件路径；全部缺失时为 None。

    Raises:
        TypeError: 候选项不是字符串。
    """
    if candidates is None:
        return None
    if isinstance(candidates, str):
        candidates = [candidates]
    for candidate in candidates:
        if not isinstance(candidate, str):
            raise TypeError(
                "{0} candidate must be a string: {1!r}".format(
                    what, candidate))
        executable = which(candidate)
        if executable is not None:
            return executable
    return None


def require_tool_candidates(candidates, label, error_cls, hint=""):
    """按候选顺序探测 PATH；全部缺失时抛 ``error_cls``。

    各工具对"clang-tidy 找不到"的异常类型与补充提示不同（audit 抛
    ``ConfigError`` 并提示版本化命令名写法，standardize 抛
    ``StandardizeError``），但"按序探测 + 列出已试候选"的逻辑只有这一份，
    候选顺序与错误文案不会漂移。

    Args:
        candidates (Iterable[str]): 候选命令名或路径，按优先级排列。
        label (str): 工具名，用于错误信息首段。
        error_cls (type): 全部缺失时抛出的异常类型。
        hint (str): 追加在错误信息末尾的提示；为空时不追加。

    Returns:
        str: 第一个命中的可执行文件路径。

    Raises:
        error_cls: 所有候选都不在 PATH 中。
    """
    if isinstance(candidates, str):
        candidates = [candidates]
    candidates = list(candidates)
    executable = resolve_tool(candidates, what=label)
    if executable is not None:
        return executable
    message = "{0} not found; checked candidates: {1}".format(
        label, ", ".join(candidates) or "（空列表）")
    raise error_cls(message + hint)
