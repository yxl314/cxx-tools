# -*- coding: utf-8 -*-
"""编译器家族判定与按编译器条件化的默认构建参数。

不同编译器家族的默认参数并不通用：``-fsanitize-address-use-after-return=always``
是 clang 系才认的 ASan 选项，g++/gcc 会直接报
``unrecognized command-line option``，让整个 cmake 配置阶段失败。默认参数与
"显式配置了不兼容参数"的诊断都从这里取同一份判定，避免配置解析、预检和
构建器各写一套规则后漂移。
"""

import re
from typing import Iterable

# 仅 clang 系支持的 sanitizer 参数前缀。gcc 系编译器带这些参数必然失败，
# 预检应报配置错误而不是等 cmake 吐原始输出。
CLANG_ONLY_SANITIZER_PREFIXES = (
    "-fsanitize-address-use-after-return",
)

# gcc 系编译器基名：``g++``/``gcc``（可带版本后缀或交叉编译三元组前缀）。
# 不能用 ``endswith("g++")``：``clang++`` 的末尾三个字符恰好也是 ``g++``。
_GCC_FAMILY_NAME = re.compile(r"(?:^|-)g(?:cc|\+\+)(?:-[0-9.]+)?$")


def compiler_basename(compiler: str) -> str:
    """返回编译器命令的基名（小写、去 ``.exe``）。

    Args:
        compiler (str): 配置里的 C++ 编译器（命令名或路径）。

    Returns:
        str: 小写基名；空值返回空串。
    """
    name = str(compiler or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name


def is_clang_family(compiler: str) -> bool:
    """判断编译器是否 clang 系列（clang++/clang-cl/版本化后缀/路径）。

    Args:
        compiler (str): 配置里的 C++ 编译器（命令名或路径）。

    Returns:
        bool: 基名以 ``clang`` 开头时返回 True。
    """
    return compiler_basename(compiler).startswith("clang")


def is_gcc_family(compiler: str) -> bool:
    """判断编译器是否 gcc 系列（g++/gcc、版本化后缀、交叉编译三元组前缀）。

    Args:
        compiler (str): 配置里的 C++ 编译器（命令名或路径）。

    Returns:
        bool: 基名是 ``g++``/``gcc``（可带版本后缀），或带交叉/工具链前缀
            （如 ``x86_64-w64-mingw32-g++``）时返回 True。
    """
    name = compiler_basename(compiler)
    if not name:
        return False
    return bool(_GCC_FAMILY_NAME.search(name))


def clang_only_sanitizer_flags(compiler: str,
                               flags: Iterable[str]) -> list[str]:
    """返回 gcc 系编译器不支持的 clang 专属 sanitizer 参数。

    只对明确的 gcc 系编译器判定：无法识别的编译器（自研 wrapper 等）不做
    猜测，避免误拦。clang 系编译器返回空列表。

    Args:
        compiler (str): 配置里的 C++ 编译器。
        flags (Iterable[str]): 编译或链接参数。

    Returns:
        list[str]: 不兼容的参数（保持原顺序）；没有时为空列表。
    """
    if not is_gcc_family(compiler):
        return []
    return [flag for flag in flags
            if flag.startswith(CLANG_ONLY_SANITIZER_PREFIXES)]
