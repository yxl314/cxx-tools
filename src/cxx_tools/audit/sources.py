# -*- coding: utf-8 -*-
"""源码文件枚举与 C++ 词法处理。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable


SOURCE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"}

# clang-tidy 只处理翻译单元；头文件由包含它的翻译单元带入。
TRANSLATION_UNIT_SUFFIXES = {".c", ".cc", ".cpp", ".cxx"}


def _is_excluded(path: Path, excluded: set[str],
                 excluded_prefixes: tuple[str, ...]) -> bool:
    """判断路径是否落在排除目录内。

    Args:
        path (Path): 待判断的源文件路径。
        excluded (set[str]): 排除路径的规范化绝对路径。
        excluded_prefixes (tuple[str, ...]): 排除目录的绝对路径前缀。

    Returns:
        bool: 命中排除路径时返回 True。
    """
    # os.path.normcase 在 POSIX 上是恒等、在 Windows 上会小写化并统一分隔符；
    # 用它比较，Windows 文件系统大小写不敏感（excludes 写 "BUILD" 也要排除
    # 实际目录 "build"），POSIX 保持大小写敏感语义。
    resolved = os.path.normcase(str(path.resolve()))
    return resolved in excluded or resolved.startswith(excluded_prefixes)


def iter_sources(root: Path, dirs: Iterable[str],
                 excludes: Iterable[str]) -> list[Path]:
    """遍历配置目录中的 C/C++ 源文件。

    Args:
        root (Path): 项目根目录。
        dirs (Iterable[str]): 相对根目录的源码目录或文件。
        excludes (Iterable[str]): 相对根目录的排除路径。

    Returns:
        list[Path]: 去重并排序后的源文件路径。
    """
    excluded = {os.path.normcase(str((root / e).resolve()))
                for e in excludes}
    excluded_prefixes = tuple(f"{e}{os.sep}" for e in excluded)
    found: list[Path] = []
    for rel in dirs:
        base = (root / rel).resolve()
        if not base.exists():
            continue
        if base.is_file():
            # 显式列出的文件同样要受 excludes 约束：配置说"这个路径不检查"
            # 时，不能因为它在 sources 里又被单独点名就绕过去。
            if (base.suffix.lower() in SOURCE_SUFFIXES
                    and not _is_excluded(base, excluded, excluded_prefixes)):
                found.append(base)
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            if _is_excluded(p, excluded, excluded_prefixes):
                continue
            found.append(p)
    return sorted(set(found))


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


def strip_cpp_literals(text: str) -> str:
    """移除 C/C++ 注释与字符串/字符字面量，保留换行以维持行号。

    注释和字符串里的关键字（例如注释中的 ``std::move``）不是代码，规则扫描
    前先剥掉；保留换行与字符宽度，这样报告里的行列号仍对得上原文。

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
                state = "char"
                out.append(" ")
                i += 1
            else:
                out.append(c)
                i += 1
        elif state == "line":
            if c == "\n":
                out.append("\n")
                state = "code"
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
                    # 否则输出会少一个换行，报告行号整体前移。
                    if text[i + 1] == "\n":
                        out.extend(" \n")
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
