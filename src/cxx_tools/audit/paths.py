# -*- coding: utf-8 -*-
"""路径工具：目录创建、路径展示与可执行文件定位。"""

from __future__ import annotations

import os
from pathlib import Path

from ..common import host

EXECUTABLE_BITS = 0o111


def ensure_dir(path: Path) -> Path:
    """创建目录并返回该目录。

    Args:
        path (Path): 待创建的目录。

    Returns:
        Path: 同一个目录路径。
    """
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_absolute_path(value: str) -> bool:
    """判断配置里的路径是否应按绝对路径处理。

    CPython 3.13 起 Windows 的 ``ntpath.isabs`` 对 "/opt/x"、"\\tools" 这类
    没有驱动器前缀的 rooted path 返回 False；配置里的 UNIX 风格绝对路径跨
    Python 版本都应按绝对路径处理，否则同一份配置在 3.12 与 3.14 上会解析成
    不同目录。POSIX 语义保持不变（只看 ``os.path.isabs``）。

    Args:
        value (str): 配置中的路径字符串。

    Returns:
        bool: 绝对路径或 Windows rooted path 返回 True。
    """
    if os.path.isabs(value):
        return True
    if not host.is_windows():
        return False
    if value.startswith(("/", "\\")):
        return True
    return len(value) > 2 and value[1] == ":" and value[2] in ("/", "\\")


def display_path(path: Path, root: Path) -> str:
    """将路径转换为相对项目根目录的显示路径。

    Args:
        path (Path): 待显示的路径。
        root (Path): 项目根目录。

    Returns:
        str: 相对路径；不在根目录内时返回原路径。
    """
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def find_executable(build_dir: Path, target: str) -> Path | None:
    """在构建目录中查找目标可执行文件。

    Windows 的构建产物是 ``<target>.exe``；候选名因此按 :func:`host.exe_suffix`
    补一次后缀（target 已带 ``.exe`` 时不重复补）。POSIX 上后缀为空串，
    候选与查找行为与原来完全一致。

    Args:
        build_dir (Path): 构建目录。
        target (str): 目标可执行文件名。

    Returns:
        Path | None: 找到的可执行文件路径；找不到时为 None。
    """
    suffixes = [""]
    suffix = host.exe_suffix()
    if target and suffix and not target.lower().endswith(suffix):
        suffixes.append(suffix)
    candidates: list[Path] = []
    if target:
        for sub in ("", "bin", "app", "release", "debug"):
            for name_suffix in suffixes:
                candidates.append(
                    (build_dir / sub / (target + name_suffix)).resolve())
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    if target:
        matches = []
        for name_suffix in suffixes:
            matches.extend(
                path for path in build_dir.rglob(target + name_suffix)
                if path.is_file() and os.access(path, os.X_OK))
        if matches:
            return sorted(matches, key=lambda path: len(path.parts))[0]
    return None
