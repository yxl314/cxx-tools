# -*- coding: utf-8 -*-
"""头文件内部步骤共享的 C++ 头文件文本工具。

两个内部步骤都要做同一类底层工作：拆分行尾注释、保持源文件原有换行风格。
把这些只依赖标准库的状态机集中在这里，避免 `order_header_sections` 和
`align_comments` 各自维护一份。

屏蔽注释与字符串的状态机由 ``common.cpp`` 唯一提供（含原始字符串与转义
处理），两个内部步骤直接从那里 import，本模块不转出。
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


def _is_digit_separator(text, index):
    """判断代码态遇到的 ``'`` 是否是 C++14 数字分隔符。

    与 :func:`cxx_tools.common.cpp.strip_cpp_literals` 的口径一致：
    ``1'000``/``0xAB'CD`` 里的 ``'`` 属于 pp-number，不是字符字面量的
    开头。行状态扫描必须做同样的区分，否则 ``int x = 1'000; /* ...``
    会被当成"未闭合字符字面量"，漏掉后面的块注释。

    Args:
        text (str): 源码文本。
        index (int): ``'`` 字符的下标。

    Returns:
        bool: 属于数字字面量时返回 True。
    """
    start = index
    while start > 0:
        previous = text[start - 1]
        if not (previous.isalnum() or previous in "_."):
            break
        start -= 1
    token = text[start:index]
    if not token:
        return False
    if token[0].isdigit():
        return True
    return len(token) > 1 and token[0] == "." and token[1].isdigit()


def _scan_line_states(text, comment_spans=None):
    """扫描文本，逐行记录跨行字面量/块注释状态和块注释统计。

    Args:
        text (str): 源码文本。
        comment_spans (list[tuple[int, int]] | None): 非 None 时收集每个块
            注释的内容区间 ``(内容起点, 内容终点)``（不含 ``/*`` 与 ``*/``
            定界符），供写回自检比较注释内容是否被改变。

    Returns:
        tuple[list[tuple[bool, bool, bool]], int, int]: 每行状态、块注释开启
        次数、块注释关闭次数。每行状态为 ``(行首在未闭合字面量内, 行首在
        未闭合块注释内, 行末在未闭合块注释内)``；行数与
        ``text.split("\\n")`` 一致。
    """
    flags = []
    opens = 0
    closes = 0
    block_open = 0
    literal_start = False
    block_start = False
    state = "code"
    raw_closing = ""
    index = 0
    length = len(text)

    def record():
        """记录当前行状态。"""
        flags.append((literal_start, block_start, state == "block"))

    while index < length:
        char = text[index]
        if char == "\n":
            record()
            literal_start = state in ("string", "char", "raw")
            block_start = state == "block"
            if state == "line":
                state = "code"
            index += 1
            continue
        if state == "block":
            if char == "*" and index + 1 < length and text[index + 1] == "/":
                closes += 1
                if comment_spans is not None:
                    comment_spans.append((block_open, index))
                state = "code"
                index += 2
                continue
            index += 1
            continue
        if state == "line":
            if char == "\\" and index + 1 < length and text[index + 1] == "\n":
                # 预处理器的行拼接：续行仍属于这条行注释，但它是新的一行。
                record()
                literal_start = False
                block_start = False
                index += 2
                continue
            index += 1
            continue
        if state == "raw":
            if text.startswith(raw_closing, index):
                index += len(raw_closing)
                state = "code"
            else:
                index += 1
            continue
        if state in ("string", "char"):
            if char == "\\":
                if index + 1 < length and text[index + 1] == "\n":
                    record()
                    literal_start = True
                    block_start = False
                    index += 2
                else:
                    index += 2
                continue
            if ((state == "string" and char == "\"")
                    or (state == "char" and char == "'")):
                state = "code"
            index += 1
            continue
        # code 态：识别注释、字面量与原始字符串的起点。
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            state = "line"
            index += 2
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            opens += 1
            block_open = index + 2
            state = "block"
            index += 2
            continue
        if char == "R" and index + 1 < length and text[index + 1] == "\"":
            cursor = index + 2
            delimiter_start = cursor
            valid = True
            while cursor < length and text[cursor] != "(":
                if (text[cursor] in " \\\t\r\n()"
                        or cursor - delimiter_start > 16):
                    valid = False
                    break
                cursor += 1
            if valid and cursor < length:
                raw_closing = ")" + text[delimiter_start:cursor] + "\""
                state = "raw"
                index = cursor + 1
                continue
        if char == "\"":
            state = "string"
            index += 1
            continue
        if char == "'":
            if not _is_digit_separator(text, index):
                state = "char"
            index += 1
            continue
        index += 1
    record()
    return flags, opens, closes


def line_states(text):
    """逐行标记"行首是否仍在跨行字面量/块注释中"。

    头文件内部步骤按行处理时必须区分"这一行是代码"与"这一行是上一行开始
    的原始字符串/块注释的续行"：例如原始字符串里的 ``///`` 不是 Doxygen
    注释，尾随块注释的续行也不是新声明的开始。行数与
    ``text.split("\\n")`` 一致。

    Args:
        text (str): 源码文本。

    Returns:
        list[tuple[bool, bool, bool]]: 每行 ``(行首在未闭合字面量内,
        行首在未闭合块注释内, 行末在未闭合块注释内)``。
    """
    return _scan_line_states(text)[0]


def block_comment_stats(text):
    """返回块注释的开启/关闭次数和结尾状态。

    Args:
        text (str): 源码文本。

    Returns:
        tuple[int, int, bool]: ``(开启次数, 关闭次数, 结尾是否仍在块注释内)``。
    """
    flags, opens, closes = _scan_line_states(text)
    return opens, closes, flags[-1][2]


def block_comment_texts(text):
    """返回文本中每个完整块注释的内容（不含定界符）。

    写回自检用它比较原文与重排后的注释内容集合：声明单元被整块移动时
    注释内容不变；一旦 ``/*`` 与 ``*/`` 的配对位置被重排改变（把代码搬进
    注释或把注释切开），内容区间就会改变。字符串/字符字面量以及行注释里
    的 ``/*`` 不是注释起点，扫描与 :func:`line_states` 共用同一状态机。

    Args:
        text (str): 源码文本。

    Returns:
        list[tuple[str, int, int]]: ``(注释内容, 内容起点, 内容终点)`` 列表，
        按出现顺序排列。未闭合的块注释（结尾仍在注释内）不会进入结果。
    """
    spans = []
    _scan_line_states(text, spans)
    return [(text[start:end], start, end) for start, end in spans]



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
