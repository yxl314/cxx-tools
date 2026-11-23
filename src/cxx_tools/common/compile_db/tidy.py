# -*- coding: utf-8 -*-
"""clang-tidy 数据库清洗与 Windows MinGW 目标参数。

clang-tidy 基于 clang，不认 GCC 的私有参数与 qmake ``precompile_header``
生成的 ``-include <TARGET>``（gcc ``.gch``）。这类内容会让整份编译命令以
clang-diagnostic-error 失败，与静态分析无关，可以剔除；清洗必须在 POSIX 与
Windows 两个平台都生效。

Windows 上还有第二类不兼容：pip 装的 clang-tidy 默认按 MSVC 目标解析标准库，
而编译数据库可能来自 MinGW/GCC。:func:`tidy_target_arguments` 是 audit 与
standardize 共用的唯一实现：只在能确定是 MinGW/GCC 编译器时补 ``--target``
（按编译器架构选 triple），能推出 MinGW 根目录时再补 ``--gcc-toolchain``。

本模块只处理条目/参数，不执行 clang-tidy。
"""

from __future__ import annotations

import os
from pathlib import Path

from .. import host
from ..process import split_args
from .constants import MINGW_I686_TARGET, MINGW_X86_64_TARGET
from .database import load_database
from .entries import entry_arguments, entry_directory


# ---- clang-tidy 数据库清洗 ----
#
# clang-tidy 基于 clang，不认 GCC 的私有参数与 qmake ``precompile_header``
# 生成的 ``-include <TARGET>``（gcc ``.gch``）。这类内容会让整份编译命令以
# clang-diagnostic-error 失败，与静态分析无关，可以剔除。所列参数来自
# MinGW GCC（win32-g++）和部分 GCC 专有开关，POSIX/Windows 都可能出现，
# 清洗必须在两个平台都生效。
_GCC_ONLY_ARGUMENTS = ("-fno-keep-inline-dllexport", "-mthreads")
_GCC_ONLY_PREFIXES = ("-Wa,",)

# qmake 的 gcc PCH 产物后缀；clang 不能直接 -include 它们。
_PCH_OUTPUT_SUFFIXES = (".gch", ".pch")

# 缺失文件的基名里出现这些预编译头常见标记时按 PCH 引用剔除。
_PCH_NAME_HINTS = ("pch", "precompiled", "precomp", "stdafx")


def is_gcc_only(argument) -> bool:
    """判断参数是否只对 GCC 有意义。

    Args:
        argument (object): 编译命令里的一个参数。

    Returns:
        bool: 需要从 clang-tidy 数据库里剔除时返回 True。
    """
    if not isinstance(argument, str):
        return False
    if argument in _GCC_ONLY_ARGUMENTS:
        return True
    return any(argument.startswith(prefix) for prefix in _GCC_ONLY_PREFIXES)


def is_pch_include(value: str, target: str = "",
                   directory: Path | None = None) -> bool:
    """保守判断 ``-include`` 的值是不是 qmake 生成的 PCH 引用。

    qmake 的 ``precompile_header`` 会给每条编译命令追加预编译头引用，clang
    不认 gcc 的 ``.gch`` 机制，会以 ``file not found [clang-diagnostic-error]``
    让整个 tidy 阶段失败。实测两种形态：

    * POSIX qmake：``-include <TARGET>``，构建目录下有 ``<TARGET>.gch``
      （目录或文件）；
    * Windows win32-g++：``-include release/pch.h``，同级有
      ``release/pch.h.gch``。

    判定必须保守，避免误删项目真实的 ``-include``：

    1. 值本身以 ``.gch``/``.pch`` 结尾（clang 不能直接 include PCH 产物）；
    2. 同级存在 ``<值>.gch``/``<值>.pch``（覆盖 win32-g++ 的
       ``release/pch.h`` 形态，即使 pch.h 源文件真实存在也按 PCH 处理）；
    3. 值的基名与 ``target`` 相同（qmake 裸 TARGET 形态；构建目录里同名的
       可执行文件不影响判定，因此先于"真实存在即保留"判断）；
    4. 值真实存在且没有 PCH 产物 → 保留（真实头文件）；
    5. 值不存在时，基名含 pch/预编译头常见名、或基名无扩展名且形如 TARGET
       （未配置 target 时放宽为任意无扩展名裸名）才剔除；缺失但看起来正常
       的头文件（``extra.h``）保留。

    Args:
        value (str): ``-include`` 后面的值。
        target (str): 工程目标名（qmake TARGET）；空串表示未配置。
        directory (Path | None): 编译命令的工作目录；None 表示当前目录。

    Returns:
        bool: 该 ``-include`` 是 PCH 引用、应从数据库剔除时返回 True。
    """
    text = str(value).strip().strip('"').strip("'")
    if not text or text.startswith("-"):
        return False
    base = Path(directory) if directory is not None else Path.cwd()
    referenced = Path(text)
    if not referenced.is_absolute():
        referenced = base / referenced
    # 1) 值本身是 PCH 产物。
    if str(referenced).lower().endswith(_PCH_OUTPUT_SUFFIXES):
        return True
    # 2) 同级 <值>.gch/.pch 存在：win32-g++ 的 ``-include release/pch.h``
    #    形态（pch.h 是真实源文件，PCH 产物是 pch.h.gch）。
    for suffix in _PCH_OUTPUT_SUFFIXES:
        if Path(str(referenced) + suffix).exists():
            return True
    name = referenced.name
    # 3) qmake 裸 TARGET 形态。构建目录里的可执行文件可能与 TARGET 同名，
    #    所以必须放在"真实存在即保留"之前。
    if target and name.casefold() == target.casefold():
        return True
    # 4) 真实存在的头文件/文件保留。
    if referenced.exists():
        return False
    # 5) 缺失的值：只有 PCH 常见形态才剔除，正常缺失头文件保留。
    lowered = name.lower()
    if any(hint in lowered for hint in _PCH_NAME_HINTS):
        return True
    if "." not in name:
        return not target or name.casefold() == target.casefold()
    return False


def clean_arguments(arguments, target: str = "",
                    directory: Path | None = None) -> list:
    """剔除 clang-tidy 无法消费的 GCC 参数与 qmake PCH 引用。

    Args:
        arguments (list): 编译命令参数列表；非字符串元素原样保留。
        target (str): 工程目标名（qmake TARGET）。
        directory (Path | None): 编译命令工作目录（相对路径按它解析）。

    Returns:
        list: 清洗后的参数列表；没有变化时内容与输入一致。
    """
    cleaned: list = []
    index = 0
    total = len(arguments)
    while index < total:
        argument = arguments[index]
        if not isinstance(argument, str):
            cleaned.append(argument)
            index += 1
            continue
        if (argument == "-include" and index + 1 < total
                and is_pch_include(arguments[index + 1], target, directory)):
            # 连同后面的值一起丢掉，避免把已剔除的 -include 留在命令里。
            index += 2
            continue
        if not is_gcc_only(argument):
            cleaned.append(argument)
        index += 1
    return cleaned


def clean_database_entries(entries: list, database, target: str = "",
                           command_style: str = "arguments"):
    """清洗数据库条目里的 GCC 私有参数与 qmake PCH 引用。

    Args:
        entries (list): compile_commands 条目列表。
        database (str | Path): 数据库路径；条目缺 ``directory`` 时按它所在目录。
        target (str): 工程目标名（qmake TARGET）。
        command_style (str): ``command`` 形态条目清洗后写成 ``arguments``
            列表（``arguments``，audit 用）还是拼回 ``command`` 字符串
            （``string``，standardize 沿用旧行为）。

    Returns:
        tuple[list, bool, list[str]]: 清洗后的条目、是否有变化、每个条目编译
        命令的首个 token（供调用方检测 MinGW/GCC 工具链）。
    """
    prepared: list = []
    changed = False
    compilers: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            prepared.append(entry)
            continue
        copied = dict(entry)
        arguments = entry_arguments(copied)
        if arguments:
            compilers.append(arguments[0])
        directory = entry_directory(copied, database)
        raw_arguments = copied.get("arguments")
        if isinstance(raw_arguments, list):
            cleaned = clean_arguments(raw_arguments, target, directory)
            if cleaned != raw_arguments:
                copied["arguments"] = cleaned
                changed = True
        elif isinstance(copied.get("command"), str):
            original = split_args(copied["command"])
            cleaned = clean_arguments(original, target, directory)
            if cleaned != original:
                changed = True
                if command_style == "string":
                    copied["command"] = " ".join(
                        item for item in cleaned if isinstance(item, str))
                else:
                    # command 字符串里的引号无法可靠重建（路径含空格时
                    # " ".join 会把参数拆坏）；统一改写为 arguments 列表，
                    # clang-tidy 同样接受，且参数边界不会丢失。
                    copied.pop("command", None)
                    copied["arguments"] = cleaned
        prepared.append(copied)
    return prepared, changed, compilers


def database_compiler(compile_dir) -> str:
    """返回编译数据库第一条命令的编译器 token（原始写法）。

    保留路径与引号：MinGW 的 target 架构（i686/i386）与根目录（``.../ucrt64``）
    要从完整 token 推断，只留基名会丢失这两类信息。无法解析时返回空串，
    调用方按"编译器未知"处理。

    Args:
        compile_dir (str | Path): compile_commands.json 所在目录。

    Returns:
        str: 编译器 token（命令首项）；数据库缺失、损坏或格式不认识时为空串。
    """
    if compile_dir is None:
        return ""
    entries = load_database(compile_dir)
    if not entries:
        return ""
    entry = entries[0]
    if not isinstance(entry, dict):
        return ""
    arguments = entry.get("arguments")
    if isinstance(arguments, list) and arguments:
        compiler = arguments[0]
    elif isinstance(entry.get("command"), str):
        # 编译器可能带引号（路径含空格，如 "C:/Program Files/.../g++.exe"）：
        # 按平台命令行规则分词，否则引号会让编译器家族判断失效。
        parts = split_args(entry["command"])
        compiler = parts[0] if parts else ""
    else:
        compiler = ""
    if not isinstance(compiler, str):
        return ""
    return compiler


def is_mingw_compiler(compiler: str) -> bool:
    """判断编译命令的编译器是否属于 MinGW/GCC 家族。

    Args:
        compiler (str): 编译命令首项（可能带路径/引号）。

    Returns:
        bool: MinGW/GCC 编译器返回 True。
    """
    name = os.path.basename(str(compiler).strip().strip('"')
                           .replace("\\", "/")).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return ("mingw" in name
            or name.startswith(("g++", "gcc", "c++", "cc"))
            or name.endswith(("-g++", "-gcc", "-gcc-")))


def mingw_target(compiler: str) -> str:
    """返回 clang 在 Windows 上应使用的 MinGW target triple。

    Args:
        compiler (str): 编译命令首项。

    Returns:
        str: ``x86_64-w64-windows-gnu`` 或 ``i686-w64-windows-gnu``。
    """
    lowered = str(compiler).replace("\\", "/").lower()
    if "i686" in lowered or "i386" in lowered:
        return MINGW_I686_TARGET
    return MINGW_X86_64_TARGET


def mingw_toolchain_root(compiler: str) -> str | None:
    """从编译器路径推导 MinGW 根目录（``.../ucrt64/bin/g++.exe`` → ``.../ucrt64``）。

    推不出（裸命令名、非绝对路径、根目录不存在）时返回 None，调用方只加
    ``--target``。不硬编码 MSYS2 路径。

    Args:
        compiler (str): 编译命令首项。

    Returns:
        str | None: MinGW 根目录（正斜杠形式）；推不出时为 None。
    """
    text = str(compiler).strip().strip('"').replace("\\", "/")
    is_absolute = (text.startswith("/")
                   or (len(text) > 2 and text[1] == ":" and text[2] == "/"))
    if not is_absolute or "/" not in text:
        return None
    directory = text.rsplit("/", 1)[0]
    if not directory.lower().endswith("/bin"):
        return None
    root = directory[: -len("/bin")]
    if root and (Path(root) / "include").is_dir():
        return root
    return None


def tidy_target_arguments(compiler: str, extra_args) -> list[str]:
    """返回 Windows 上要追加给 clang-tidy 的 MinGW 目标参数。

    audit 与 standardize 共用的唯一实现。pip 版 clang-tidy 默认按 MSVC 目标
    解析标准库；工程的编译数据库来自 MinGW 的 g++ 时，两者混用会把 MSVC
    头文件当标准库，需要补 GNU 目标。判定只认能确认属于 MinGW/GCC 家族的
    编译器：

    - 编译器是 GNU 系（g++/gcc/cc、含 ``mingw`` 或 ``-g++`` 后缀）→ 追加；
    - 编译器是 ``cl``/``clang-cl``（MSVC ABI）或 ``clang++`` 等自带目标的
      编译器 → 不追加（强加 GNU 目标会让 clang-tidy 按错误的 libstdc++ 解析）；
    - 编译器未知（数据库缺失/损坏/无编译器）→ 不猜，不追加；
    - 用户 ``tidy_extra_args`` 里已经写了 ``--target`` → 不重复追加。

    target triple 按编译器 token 的架构选择（i686/i386 → i686，其余
    x86_64）；能从 ``.../<toolchain>/bin/<compiler>`` 推出 MinGW 根目录时，
    再补 ``--gcc-toolchain``。POSIX 上恒返回空列表。

    Args:
        compiler (str): 数据库首条编译命令的编译器 token（见
            :func:`database_compiler`）；空串表示未知。
        extra_args (list[str] | None): 用户配置的额外 clang-tidy 参数。

    Returns:
        list[str]: 要追加的参数。
    """
    if not host.is_windows():
        return []
    text = str(compiler or "").strip().strip('"').strip("'")
    if not text or not is_mingw_compiler(text):
        return []
    configured = " ".join(extra_args or [])
    extra: list[str] = []
    if "--target" not in configured:
        extra.append("--extra-arg=--target=" + mingw_target(text))
    toolchain = mingw_toolchain_root(text)
    if toolchain and "--gcc-toolchain" not in configured:
        extra.append("--extra-arg=--gcc-toolchain=" + toolchain)
    return extra

