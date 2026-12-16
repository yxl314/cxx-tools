# -*- coding: utf-8 -*-
"""编译数据库条目解析、include 目录提取与 latin-1 乱码检测。

外部工具（compiledb 等）生成的数据库可能包含编码损坏的路径，或指向不存在
的文件/头文件目录。这里只做纯数据解析：把 ``arguments``/``command`` 归一成
参数列表、提取 ``-I``/``-isystem`` 等头文件目录、识别乱码特征，供
:mod:`cxx_tools.common.compile_db.database` 做健全性校验，也供 clang-tidy
数据库清洗判断 ``-include`` 的真实含义。

不主动读写文件、不执行命令。
"""

import os
from pathlib import Path

from ..process import split_args


# ---- latin-1 乱码检测 ----
#
# UTF-8 多字节序列被按 latin-1 解码后会落在这些区间，形成
# "æ¡\x8cé\x9d¢" 一类乱码。单凭字符分布无法区分"合法的拉丁补充字符"与
# "被解码的续字节"，因此强信号直接判定，弱信号加权判定：
#   * 出现 C1 控制字符（0x80-0x9F）直接判定损坏；
#   * U+FFFD 说明解码时已发生替换，直接判定损坏；
#   * 0xC2/0xC3 后紧跟高位字符（UTF-8 双字节字符被解码）直接判定损坏；
#   * 连续 0xA0-0xBF 是 UTF-8 续字节被解码的典型特征，但合法的 ``°±``/
#     ``«»``/``µ¶`` 也落在这个区间，所以只在连续 >= 3 个、或紧跟在 UTF-8
#     首字节形态（0xC2-0xF4，如 "æ¡£" 的 E6）之后连续 >= 2 个时判定损坏。
_MOJIBAKE_C1_MAX = 0x9F
_MOJIBAKE_CONTINUATION_LOW = 0xA0
_MOJIBAKE_CONTINUATION_HIGH = 0xBF
_MOJIBAKE_CONTINUATION_MIN = 2
_MOJIBAKE_CONTINUATION_STRONG_MIN = 3
_MOJIBAKE_LEAD_LOW = 0xC2
_MOJIBAKE_LEAD_HIGH = 0xF4
_MOJIBAKE_DOUBLE_BYTE_LEADS = (0xC2, 0xC3)


def looks_like_mojibake(text: str) -> bool:
    """判断文本是否带有 latin-1 乱码特征。

    只看字符分布，不猜原文编码：错按 latin-1 解码的 UTF-8 多字节序列会留下
    C1 控制字符、U+FFFD 或"UTF-8 首字节形态 + 续字节字符"的组合。连续
    0xA0-0xBF 本身只是弱信号（合法 ``°±``/``«»``/``µ¶`` 也在该区间），必须
    有首字节形态或足够长的连续段才判定损坏，避免合法数据库被判乱码。

    Args:
        text (str): 待检查的值；传入非字符串时返回 False。

    Returns:
        bool: 疑似乱码时返回 True。
    """
    if not isinstance(text, str):
        return False
    continuation = 0
    run_has_lead = False
    previous = 0
    for character in text:
        code = ord(character)
        if code == 0xFFFD:
            return True
        if 0x80 <= code <= _MOJIBAKE_C1_MAX:
            return True
        if _MOJIBAKE_CONTINUATION_LOW <= code <= _MOJIBAKE_CONTINUATION_HIGH:
            continuation += 1
            if continuation == 1:
                # 连续段起点之前是 UTF-8 首字节形态时，两个续字节字符就足以
                # 判定（"æ¡£"：E6 A1 A3）；否则要更长的连续段。
                run_has_lead = (_MOJIBAKE_LEAD_LOW <= previous
                                <= _MOJIBAKE_LEAD_HIGH)
            if continuation >= _MOJIBAKE_CONTINUATION_STRONG_MIN or (
                    run_has_lead
                    and continuation >= _MOJIBAKE_CONTINUATION_MIN):
                return True
        else:
            continuation = 0
            run_has_lead = False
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

    条目 ``directory`` 可以是任意 JSON 字符串，包括含 NUL 的非法路径（
    ``json.loads`` 允许 ``\\u0000``）。不能靠"``resolve()`` 会抛
    ``ValueError``"来判断非法——Windows 的 ``Path.resolve()`` 对含 NUL 的
    路径可能静默返回词法路径，不抛异常。这里先用
    :func:`entry_path_problem` 显式检查，非法时退回未解析的路径，由校验层
    把它收敛成条目问题，而不是让"坏数据库诊断"自己崩溃或把坏路径当成有效
    工作目录。

    Args:
        entry (dict): compile_commands.json 的单条记录。
        database (Path): 数据库路径；条目没有 ``directory`` 时按它所在目录。

    Returns:
        Path: 工作目录。
    """
    raw = entry.get("directory") if isinstance(entry, dict) else None
    if isinstance(raw, str) and raw.strip():
        if entry_path_problem(raw) is not None:
            return Path(raw)
        path = Path(raw)
        try:
            if not path.is_absolute():
                path = Path(os.path.abspath(str(path)))
            return path.resolve()
        except (OSError, ValueError):
            return path
    return Path(database).parent


def entry_path_problem(value):
    """返回条目路径值无法用于文件系统访问的原因；可用时返回 None。

    编译数据库是 JSON，``json.loads`` 允许 ``\\u0000`` 等转义。含 NUL 的
    路径在 POSIX 的 ``lstat`` 上抛 ``ValueError``，但 Windows 的
    ``Path.resolve()``/``ntpath`` 可能只做词法规范化、不报错——校验器不能
    依赖"哪个平台的哪个 API 会抛异常"来判断非法，必须按路径文本显式检测
    （NUL 在 Windows 与 POSIX 上都不是合法路径字符）。

    只探测"能否交给文件系统 API"（存在性是另一项检查），因此不存在的合法
    路径返回 None。

    Args:
        value (object): 条目里的路径值（``directory``/``file``/``-I`` 目录）。

    Returns:
        str | None: 无法用于文件系统访问的原因；合法/非字符串时返回 None。
    """
    if not isinstance(value, str):
        return None
    if "\x00" in value:
        return "embedded NUL character"
    try:
        os.stat(value)
    except OSError:
        return None
    except ValueError as exc:
        return str(exc) or "invalid path"
    return None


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

