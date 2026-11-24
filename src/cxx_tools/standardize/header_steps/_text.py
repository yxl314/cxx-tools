# -*- coding: utf-8 -*-
"""头文件内部步骤共享的 C++ 头文件文本工具。

两个内部步骤都要做同一类底层工作：屏蔽注释/字符串、拆分行尾注释、
保持源文件原有换行风格。把这些只依赖标准库的状态机集中在这里，避免
`order_header_sections` 和 `align_comments` 各自维护一份。
"""


def normalize_newlines(text):
    """把 CRLF 统一成 LF，并返回原换行风格。

    Args:
        text (str): 原始文本。

    Returns:
        tuple[str, str]: ``(LF 文本, 原换行符)``。
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    if newline == "\r\n":
        return text.replace("\r\n", "\n"), newline
    return text, newline


def restore_newlines(text, newline):
    """把 LF 文本恢复成原换行风格。

    Args:
        text (str): LF 文本。
        newline (str): ``normalize_newlines()`` 返回的换行符。

    Returns:
        str: 使用原换行风格的文本。
    """
    if newline == "\r\n":
        return text.replace("\n", "\r\n")
    return text


def apply_preserving_newlines(text, callback):
    """在 LF 文本上执行回调，并恢复原换行风格。

    Args:
        text (str): 原始文本。
        callback (callable): 接收 LF 文本、返回 LF 文本的函数。

    Returns:
        str: 回调结果，换行风格与输入一致。
    """
    normalized, newline = normalize_newlines(text)
    return restore_newlines(callback(normalized), newline)


def mask_comments_strings(text):
    """用空格替换注释和字符串内容，保留换行与字符位置。

    Args:
        text (str): 原始文本。

    Returns:
        str: 与输入等长、注释/字符串内容被空格替换的文本。
    """
    out = []
    index = 0
    length = len(text)
    in_block = False
    in_string = None
    while index < length:
        char = text[index]
        if in_block:
            if text.startswith("*/", index):
                out.append("  ")
                index += 2
                in_block = False
            else:
                out.append("\n" if char == "\n" else " ")
                index += 1
            continue
        if in_string is not None:
            if char == "\\":
                out.append("  ")
                if index + 1 < length:
                    if text[index + 1] == "\n":
                        out.append("\n")
                    else:
                        out.append(" ")
                index += 2
                continue
            if char == in_string:
                out.append(" ")
                in_string = None
                index += 1
                continue
            out.append("\n" if char == "\n" else " ")
            index += 1
            continue
        if text.startswith("//", index):
            end = text.find("\n", index)
            if end < 0:
                out.append(" " * (length - index))
                break
            out.append(" " * (end - index))
            index = end
            continue
        if text.startswith("/*", index):
            out.append("  ")
            index += 2
            in_block = True
            continue
        if char in ("\"", "'"):
            out.append(" ")
            in_string = char
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def split_line_comment(line):
    """拆分行尾注释。

    Args:
        line (str): 单行文本，可以包含字符串/字符常量。

    Returns:
        tuple[str, str, str] | None: ``(注释前代码, 注释标记, 注释文字)``；
        没有行尾注释时返回 None。标记包括 ``//``、``///<``、``//!<``。
    """
    in_string = False
    in_char = False
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if in_string or in_char:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                in_string = False
                in_char = False
                quote = ""
            index += 1
            continue
        if char in ("\"", "'"):
            in_string = char == "\""
            in_char = char == "'"
            quote = char
            index += 1
            continue
        if line.startswith("///<", index):
            return line[:index], "///<", line[index + 4:].strip()
        if line.startswith("//!<", index):
            return line[:index], "//!<", line[index + 4:].strip()
        if line.startswith("//", index):
            return line[:index], "//", line[index + 2:].strip()
        index += 1
    return None


def strip_line_comment(line):
    """删除一行中的行尾注释，保留注释前代码。

    Args:
        line (str): 单行文本。

    Returns:
        str: 注释前代码；没有注释时返回原行。
    """
    parts = split_line_comment(line)
    if parts is None:
        return line
    return parts[0]


def in_template_parameter_list(text, position):
    """判断 position 是否位于未结束的模板参数列表 ``<...>`` 内。

    只做保守的字符扫描：从 position 向前跳过配对的 ``>``/``<``，遇到
    ``;``、``{``、``}`` 说明已经离开声明范围。用于排除
    ``template <class T, class U>`` 中的 ``class U`` 被误认成类定义。

    Args:
        text (str): 已屏蔽注释/字符串的文本。
        position (int): 待判断位置（通常是 ``class``/``struct`` 关键字起点）。

    Returns:
        bool: 位于模板参数列表内时返回 True。
    """
    depth = 0
    index = position - 1
    while index >= 0:
        char = text[index]
        if char == ">":
            depth += 1
        elif char == "<":
            if depth == 0:
                return True
            depth -= 1
        elif char in ";{}":
            return False
        index -= 1
    return False
