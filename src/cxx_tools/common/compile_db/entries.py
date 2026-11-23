# -*- coding: utf-8 -*-
"""编译数据库条目解析、include 目录提取与 latin-1 乱码检测。

外部工具（compiledb 等）生成的数据库可能包含编码损坏的路径，或指向不存在
的文件/头文件目录。这里只做纯数据解析：把 ``arguments``/``command`` 归一成
参数列表、提取 ``-I``/``-isystem`` 等头文件目录、识别乱码特征，供
:mod:`cxx_tools.common.compile_db.database` 做健全性校验，也供 clang-tidy
数据库清洗判断 ``-include`` 的真实含义。

不主动读写文件、不执行命令。
"""

from __future__ import annotations

import os
from pathlib import Path

from ..process import split_args


# ---- latin-1 乱码检测 ----
#
# UTF-8 多字节序列被按 latin-1 解码后会落在这些区间，形成
# "æ¡\x8cé\x9d¢" 一类乱码。单个带重音字符（Café）是合法的，因此：
#   * 出现 C1 控制字符（0x80-0x9F）直接判定损坏；
#   * 0xA0-0xBF 连续两个及以上（UTF-8 续字节被解码的典型特征）判定损坏；
#   * 0xC2/0xC3 后紧跟高位字符（UTF-8 双字节字符被解码）判定损坏；
#   * U+FFFD 说明解码时已发生替换，同样判定损坏。
_MOJIBAKE_C1_MAX = 0x9F
_MOJIBAKE_CONTINUATION_LOW = 0xA0
_MOJIBAKE_CONTINUATION_HIGH = 0xBF
_MOJIBAKE_CONTINUATION_MIN = 2
_MOJIBAKE_DOUBLE_BYTE_LEADS = (0xC2, 0xC3)


def looks_like_mojibake(text: str) -> bool:
    """判断文本是否带有 latin-1 乱码特征。

    只看字符分布，不猜原文编码：错按 latin-1 解码的 UTF-8 多字节序列会留下
    C1 控制字符与连续的 0xA0-0xBF 续字节字符，正常路径几乎不会出现。

    Args:
        text (object): 待检查的值；非字符串返回 False。

    Returns:
        bool: 疑似乱码时返回 True。
    """
    if not isinstance(text, str):
        return False
    continuation = 0
    previous = 0
    for character in text:
        code = ord(character)
        if code == 0xFFFD:
            return True
        if 0x80 <= code <= _MOJIBAKE_C1_MAX:
            return True
        if _MOJIBAKE_CONTINUATION_LOW <= code <= _MOJIBAKE_CONTINUATION_HIGH:
            continuation += 1
            if continuation >= _MOJIBAKE_CONTINUATION_MIN:
                return True
        else:
            continuation = 0
        if previous in _MOJIBAKE_DOUBLE_BYTE_LEADS and code >= 0x80:
            return True
        previous = code
    return False

# ---- 条目解析 ----

# 编译参数里的头文件目录开关；分开写（``-I dir``）与粘连写（``-Idir``）都支持。
_INCLUDE_ARGUMENT_PREFIXES = ("-I", "-isystem", "-iquote", "-idirafter")


def entry_arguments(entry: dict) -> list[str] | None:
    """返回编译数据库条目的参数列表。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Returns:
        list[str] | None: 参数列表；无法解析时返回 None。
    """
    if not isinstance(entry, dict):
        return None
    arguments = entry.get("arguments")
    if isinstance(arguments, list) and arguments:
        return [str(item) for item in arguments]
    command = entry.get("command")
    if isinstance(command, str) and command.strip():
        return split_args(command)
    return None


def entry_include_dirs(arguments: list[str]) -> list[str]:
    """从编译参数里提取 ``-I``/``-isystem`` 等头文件目录。

    Args:
        arguments (list[str]): 编译命令参数列表。

    Returns:
        list[str]: 头文件目录原始值（可能是相对路径）。
    """
    directories: list[str] = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if (isinstance(argument, str)
                and argument in _INCLUDE_ARGUMENT_PREFIXES
                and index + 1 < len(arguments)):
            directories.append(arguments[index + 1])
            index += 2
            continue
        if isinstance(argument, str):
            for prefix in _INCLUDE_ARGUMENT_PREFIXES:
                if argument.startswith(prefix) and len(argument) > len(prefix):
                    directories.append(argument[len(prefix):])
                    break
        index += 1
    return directories


def entry_directory(entry: dict, database: Path) -> Path:
    """返回编译数据库条目解析路径时使用的工作目录。

    条目带 ``directory`` 时用它（相对值按当前工作目录绝对化并解析符号链接），
    否则按数据库所在目录。条目缺 ``directory`` 是数据库结构问题，clang-tidy
    会退回猜测参数，校验层会另外报出。

    Args:
        entry (dict): compile_commands.json 的单条记录。
        database (Path): 数据库路径；条目没有 ``directory`` 时按它所在目录。

    Returns:
        Path: 工作目录。
    """
    raw = entry.get("directory") if isinstance(entry, dict) else None
    if isinstance(raw, str) and raw.strip():
        path = Path(raw)
        if not path.is_absolute():
            path = Path(os.path.abspath(str(path)))
        try:
            return path.resolve()
        except OSError:
            return path
    return Path(database).parent


def _entry_text_parts(entry: dict):
    """逐项产出条目里可能含路径/命令的字符串，供乱码检查。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Yields:
        str: 待检查文本。
    """
    for key in ("directory", "file", "command", "output"):
        value = entry.get(key)
        if isinstance(value, str):
            yield value
    arguments = entry.get("arguments")
    if isinstance(arguments, list):
        for item in arguments:
            if isinstance(item, str):
                yield item


def entry_is_encoding_damaged(entry: dict) -> bool:
    """判断一条数据库记录的路径/命令是否疑似编码损坏。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Returns:
        bool: 路径、命令、参数或 include 目录带 latin-1 乱码特征时返回 True。
    """
    if not isinstance(entry, dict):
        return False
    if any(looks_like_mojibake(text) for text in _entry_text_parts(entry)):
        return True
    arguments = entry_arguments(entry) or []
    if any(looks_like_mojibake(argument) for argument in arguments):
        return True
    return any(looks_like_mojibake(directory)
               for directory in entry_include_dirs(arguments))

