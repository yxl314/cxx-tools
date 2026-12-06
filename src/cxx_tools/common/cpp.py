# -*- coding: utf-8 -*-
"""C/C++ 词法级文本处理：把注释与字面量替换成空格但保留位置。

audit 的规则扫描与 standardize 的头文件步骤都需要"只留下代码本身、行列号
不变"的文本；状态机只在这里维护一份，转义、原始字符串、块注释等边界不会
出现两处差异。
"""


def _raw_string_end(text: str, start: int) -> int | None:
    """返回 C++ 原始字符串字面量的结束位置。

    原始字符串形态为 ``R"delimiter(...)delimiter"``（``u8``/``u``/``U``/``L``
    前缀与 ``R`` 紧邻时不单独处理，调用方从 ``R`` 处开始屏蔽即可）。定界符
    最多 16 个字符且不能含空格、括号、反斜杠；找不到合法定界符时返回 None，
    调用方按普通代码字符处理。

    Args:
        text (str): 源码文本。
        start (int): ``R`` 字符的下标。

    Returns:
        int | None: 字面量结束后的下标（未闭合时返回文本长度）；不是合法原始
        字符串时为 None。
    """
    index = start + 2
    delimiter_start = index
    while index < len(text):
        char = text[index]
        if char == "(":
            delimiter = text[delimiter_start:index]
            if (len(delimiter) > 16
                    or any(item in " \\\t\r\n()" for item in delimiter)):
                return None
            closing = ")" + delimiter + '"'
            found = text.find(closing, index + 1)
            if found < 0:
                return len(text)
            return found + len(closing)
        if char in " \\\t\r\n()":
            return None
        index += 1
    return None


def _is_digit_separator(text: str, index: int) -> bool:
    """判断代码态遇到的 ``'`` 是否是 C++14 数字分隔符。

    数字分隔符是 pp-number 的一部分（``1'000``、``0xAB'CD``、
    ``1'000'000``），不是字符字面量的开头。从 ``'`` 向前收集 pp-number
    允许的续接字符（字母数字、下划线、点）：token 以数字开头（或
    ``.数字`` 开头）就是数字字面量。这样 ``L'a'``、``u8'a'`` 这类带前缀的
    字符字面量不会被误判（token 以字母开头）。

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


def strip_cpp_literals(text: str) -> str:
    """移除 C/C++ 注释与字符串/字符字面量，保留换行以维持行号。

    注释和字符串里的关键字（例如注释中的 ``std::move``）不是代码，规则扫描
    前先剥掉；保留换行与字符宽度，这样报告里的行列号仍对得上原文。支持的
    语法包括：``//`` 与 ``/* */`` 注释、普通/转义字符串与字符字面量、
    ``L'x'``/``u8"..."`` 等带前缀的字面量、C++11 原始字符串
    （``R"delim(...)delim"``）、C++14 数字分隔符（``1'000``、
    ``0xAB'CD``，属于代码而不是字符字面量），以及预处理器的行拼接
    （``\\`` 续行：行注释与字符串里的续行保持原状态；LF 与 CRLF 换行都认）。

    Args:
        text (str): 原始源码文本。

    Returns:
        str: 与原文等长的文本，注释和字面量被替换为空格（换行保留）。
    """
    out: list[str] = []
    i = 0
    n = len(text)
    state = "code"
    while i < n:
        c = text[i]
        if state == "code":
            if c == "R" and i + 1 < n and text[i + 1] == '"':
                # C++11 原始字符串可以包含未转义的引号（R"x(a "b")x"），
                # 按普通字符串状态机会在内层引号处提前退出，把字面量内容当成
                # 代码扫描（误报 std::move/lambda 等）。
                raw_end = _raw_string_end(text, i)
                if raw_end is not None:
                    for raw_char in text[i:raw_end]:
                        out.append("\n" if raw_char == "\n" else " ")
                    i = raw_end
                    continue
            if c == "/" and i + 1 < n and text[i + 1] == "/":
                state = "line"
                out.extend("  ")
                i += 2
            elif c == "/" and i + 1 < n and text[i + 1] == "*":
                state = "block"
                out.extend("  ")
                i += 2
            elif c == "\"":
                state = "string"
                out.append(" ")
                i += 1
            elif c == "\x27":
                if _is_digit_separator(text, i):
                    # C++14 数字分隔符：只是数字字面量的一部分，按代码原样
                    # 输出。若按字符字面量处理，状态机会在下一个引号前把后续
                    # 代码全部当字面量屏蔽（静默漏报/漏改）。
                    out.append(c)
                    i += 1
                else:
                    state = "char"
                    out.append(" ")
                    i += 1
            else:
                out.append(c)
                i += 1
        elif state == "line":
            if c == "\\" and i + 1 < n and text[i + 1] == "\n":
                # 预处理器的行拼接先于注释识别：行注释以反斜杠续行时，下一
                # 行仍然在注释里。只按 "\n" 结束注释会把续行上的代码
                # （例如注释里的示例调用）当成真实代码扫描，产生误报。
                out.extend(" \n")
                i += 2
            elif c == "\\" and text[i + 1:i + 3] == "\r\n":
                # CRLF 源（Windows 工程/VS 保存）里行尾是 "\"+CR+LF；标准规定
                # 反斜杠后跟换行（CRLF 也是一个换行）即拼接，下一行仍在注释
                # 里。只认 "\"+\n 会让续行被当代码，rename 改到注释中的示例。
                # 输出等长：反斜杠与 CR 各换一个空格，LF 保留。
                out.extend("  \n")
                i += 3
            elif c == "\n":
                out.append("\n")
                state = "code"
                i += 1
            else:
                out.append(" ")
                i += 1
        elif state == "block":
            if c == "*" and i + 1 < n and text[i + 1] == "/":
                out.extend("  ")
                i += 2
                state = "code"
            else:
                out.append("\n" if c == "\n" else " ")
                i += 1
        else:
            if c == "\\":
                if i + 1 < n:
                    # 字符串里的反斜杠续行合法：反斜杠和换行都要保留，
                    # 否则输出会少一个换行，报告行号整体前移。CRLF 源里
                    # 换行是 "\"+CR+LF，同样要保留换行并保持输出等长。
                    if text[i + 1] == "\n":
                        out.extend(" \n")
                    elif text[i + 1:i + 3] == "\r\n":
                        out.extend("  \n")
                        i += 3
                        continue
                    else:
                        out.extend("  ")
                    i += 2
                else:
                    out.append(" ")
                    i += 1
            elif (state == "string" and c == "\"") or (state == "char" and c == "\x27"):
                out.append(" ")
                i += 1
                state = "code"
            else:
                out.append("\n" if c == "\n" else " ")
                i += 1
    return "".join(out)
