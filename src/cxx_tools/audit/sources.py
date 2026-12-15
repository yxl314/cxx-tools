# -*- coding: utf-8 -*-
"""源码文件枚举。C/C++ 词法处理（屏蔽注释/字面量）在 common.cpp。"""

from pathlib import Path
from typing import Iterable

from ..common.compile_db.constants import SOURCE_SUFFIXES
from ..common.pathmatch import ExcludeMatcher


def _resolved(path: Path) -> Path:
    """返回解析符号链接后的路径；解析失败时退回原路径。

    Args:
        path (Path): 已存在的文件路径。

    Returns:
        Path: 真实路径；``resolve`` 抛出 ``OSError``（例如符号链接环）时
        退回原路径。
    """
    try:
        return path.resolve()
    except OSError:
        return path


def iter_sources(root: Path, dirs: Iterable[str],
                 excludes: Iterable[str]) -> list[Path]:
    """遍历配置目录中的 C/C++ 源文件。

    排除匹配以项目根的**原始写法**为基准（不先 ``resolve``）：项目路径本身
    含符号链接（``~/proj`` 指向其它位置、Windows junction 等）时，先解析
    会让 ``ExcludeMatcher`` 把路径算成"项目根之外"，相对 excludes 被静默
    跳过（``build/``、``src/gen`` 不再生效）。返回的路径仍然解析成真实路径，
    以便调用方去重与比较。

    Args:
        root (Path): 项目根目录。
        dirs (Iterable[str]): 相对根目录的源码目录或文件。
        excludes (Iterable[str]): 排除模式，支持 glob。

    Returns:
        list[Path]: 去重并排序后的源文件路径。
    """
    matcher = ExcludeMatcher(root, excludes)
    found: list[Path] = []
    for rel in dirs:
        base = root / rel
        if not base.exists():
            continue
        if base.is_file():
            # 显式列出的文件同样要受 excludes 约束：配置说"这个路径不检查"
            # 时，不能因为它在 sources 里又被单独点名就绕过去。
            if (base.suffix.lower() in SOURCE_SUFFIXES
                    and not matcher.matches(base)):
                found.append(_resolved(base))
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            if matcher.matches(p):
                continue
            found.append(_resolved(p))
    return sorted(set(found))
