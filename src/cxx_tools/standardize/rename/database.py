# -*- coding: utf-8 -*-
"""改名用的编译数据库规范化。

clang-tidy 报诊断时用的是"头文件被包含时的拼写"：``-I`` 是相对路径时，头文件
路径也会带相对段（``../../external/../../public/...``），``--header-filter`` 用它
做匹配。作用域是绝对路径集合，相对拼写会让过滤失效——头文件里的声明不被修，
引用点却被修，编译随即失败。

这里把 ``-I`` / ``-isystem`` / ``-iquote`` / ``-idirafter`` 的相对值按条目的
``directory`` 解析成绝对路径，写一份只给改名流水线用的数据库；原始
``compile_commands.json`` 不动。
"""

import os

from cxx_tools.common.compile_db.database import (database_path, load_entries,
                                                  write_database)
from cxx_tools.common.compile_db.entries import (entry_arguments,
                                                 entry_directory)

from ..errors import StandardizeError


# 带独立参数的包含目录选项；``-I`` 也允许 ``-I<dir>`` 的连接写法（两种都要
# 绝对化：部分生成器/bear/手写数据库会写成分开的 ``-I ../include``，与
# ``-isystem`` 的分开写法统一处理，M4）。
_SEPARATE_FLAGS = ("-I", "-isystem", "-iquote", "-idirafter")
_JOINED_PREFIXES = ("-I",)
_JOINED_EQUALS = ("-isystem=", "-iquote=", "-idirafter=")

# 规范化后的数据库子目录名。
DATABASE_DIR_NAME = "rename-db"


def _absolutize_argument(value, base):
    """把相对包含目录解析成绝对路径。

    Args:
        value (str): 选项值。
        base (str): 条目目录。

    Returns:
        str: 绝对路径；原本就是绝对路径时原样返回。
    """
    if not value or os.path.isabs(value):
        return value
    return os.path.normpath(os.path.join(base, value))


def _absolutize_arguments(arguments, base):
    """改写一条编译命令里的包含目录。

    Args:
        arguments (list[str]): 编译参数。
        base (str): 条目目录。

    Returns:
        tuple[list[str], bool]: ``(新参数, 是否有改动)``。
    """
    result = []
    changed = False
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument in _SEPARATE_FLAGS and index + 1 < len(arguments):
            value = _absolutize_argument(arguments[index + 1], base)
            changed = changed or value != arguments[index + 1]
            result.extend([argument, value])
            index += 2
            continue
        for prefix in _JOINED_EQUALS:
            if argument.startswith(prefix):
                value = _absolutize_argument(argument[len(prefix):], base)
                changed = changed or value != argument[len(prefix):]
                result.append(prefix + value)
                break
        else:
            for prefix in _JOINED_PREFIXES:
                if argument.startswith(prefix) and len(argument) > len(prefix):
                    value = _absolutize_argument(argument[len(prefix):], base)
                    changed = changed or value != argument[len(prefix):]
                    result.append(prefix + value)
                    break
            else:
                result.append(argument)
        index += 1
    return result, changed


def absolutize(database):
    """写一份包含目录全为绝对路径的编译数据库。

    没有相对包含目录时直接返回原目录，不产生副作用。

    Args:
        database (str): 原编译数据库目录（含 ``compile_commands.json``）。

    Returns:
        str: 供改名流水线使用的数据库目录。

    Raises:
        StandardizeError: 数据库不可读或写不出去。
    """
    source = database_path(database)
    entries = load_entries(source)
    if entries is None:
        raise StandardizeError(
            "cannot read compile database: {0}".format(source))
    prepared = []
    changed = False
    for entry in entries:
        if not isinstance(entry, dict):
            prepared.append(entry)
            continue
        arguments = entry_arguments(entry)
        if arguments is None:
            prepared.append(entry)
            continue
        base = str(entry_directory(entry, source))
        rewritten, touched = _absolutize_arguments(arguments, base)
        entry = dict(entry)
        entry.pop("command", None)
        entry["arguments"] = rewritten
        prepared.append(entry)
        changed = changed or touched
    if not changed:
        return database
    target_dir = os.path.join(database, DATABASE_DIR_NAME)
    try:
        os.makedirs(target_dir, exist_ok=True)
        write_database(database_path(target_dir), prepared)
    except OSError as exc:
        raise StandardizeError(
            "cannot write normalized compile database: {0}".format(exc))
    return target_dir
