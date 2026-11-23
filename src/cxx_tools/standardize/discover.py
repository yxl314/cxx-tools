# -*- coding: utf-8 -*-
"""C/C++ 源文件发现和路径黑名单过滤。"""

import fnmatch
import os

from cxx_tools.common.paths import is_absolute_path, is_within

from ..common import host
from .errors import StandardizeError


SOURCE_SUFFIXES = frozenset((
    ".c", ".cc", ".cpp", ".cxx",
    ".h", ".hh", ".hpp", ".hxx",
))
_SOURCE_SUFFIX_TUPLE = tuple(SOURCE_SUFFIXES)


def _relative(root, path):
    """返回相对项目根目录的路径，统一使用斜杠。

    Args:
        root (str): 项目根目录。
        path (str): 待转换的路径。

    Returns:
        str: 使用 ``/`` 分隔的相对路径。

    Raises:
        StandardizeError: 路径在项目根之外。
    """
    rel = os.path.relpath(path, root)
    if rel == os.pardir or rel.startswith(os.pardir + host.path_sep()):
        raise StandardizeError("path is outside project root: {0}".format(path))
    return rel.replace(host.path_sep(), "/")


def _match_pattern(rel, pattern):
    """判断相对路径是否匹配黑名单模式。

    Args:
        rel (str): 使用 ``/`` 分隔的相对路径。
        pattern (str): 黑名单模式，可以是路径、目录名或 glob。

    Returns:
        bool: 匹配时返回 True。
    """
    pattern = pattern.replace(host.path_sep(), "/").strip("/")
    if not pattern:
        return False
    if any(char in pattern for char in "*?["):
        if fnmatch.fnmatch(rel, pattern):
            return True
        return fnmatch.fnmatch(rel, pattern + "/*")
    parts = rel.split("/")
    if "/" in pattern:
        return rel == pattern or rel.startswith(pattern + "/")
    return pattern in parts


def _is_excluded(root, path, patterns, fixed_dirs):
    """判断路径是否被黑名单或固定目录排除。

    Args:
        root (str): 项目根目录。
        path (str): 待检查路径。
        patterns (list[str]): 配置中的黑名单模式。
        fixed_dirs (list[str]): 固定排除的目录（构建目录、暂存区、
            版本库元数据）。

    Returns:
        bool: 被排除时返回 True。
    """
    for fixed in fixed_dirs:
        if is_within(fixed, path):
            return True
    rel = _relative(root, path)
    for pattern in patterns:
        if is_absolute_path(pattern):
            absolute = os.path.abspath(pattern)
            if path == absolute or is_within(absolute, path):
                return True
        elif _match_pattern(rel, pattern):
            return True
    return False


def _sorted_entries(path):
    """返回排序后的目录项，保证并行前结果稳定。

    Args:
        path (str): 目录路径。

    Returns:
        list[str]: 排序后的子项绝对路径。

    Raises:
        StandardizeError: 目录无法读取。
    """
    entries = []
    try:
        names = os.listdir(path)
    except OSError as exc:
        raise StandardizeError("cannot list {0}: {1}".format(path, exc))
    for name in sorted(names):
        entries.append(os.path.join(path, name))
    return entries


def discover_files(cfg):
    """发现待处理文件并应用路径黑名单。

    Args:
        cfg (dict): 标准化后的完整配置。

    Returns:
        list[str]: 排序后的文件绝对路径。

    Raises:
        StandardizeError: 目标路径越界或目录无法读取。
    """
    root = cfg["root"]
    patterns = list(cfg["exclude"])
    fixed_dirs = [
        cfg["build_dir"], cfg["stage_dir"],
        os.path.join(root, ".git"),
        os.path.join(root, ".svn"),
        os.path.join(root, ".hg"),
    ]
    found = []
    seen = set()

    def _add_file(path):
        """添加一个未处理过的源文件。

        Args:
            path (str): 源文件路径。
        """
        real = os.path.realpath(path)
        # Windows 路径大小写不敏感：同一文件写成不同大小写时 realpath 未必
        # 归一化大小写，去重键统一用 normcase，避免重复处理同一文件。
        key = os.path.normcase(real)
        if key in seen:
            return
        seen.add(key)
        found.append(path)

    def _walk(path):
        """递归遍历目录，跳过黑名单路径与符号链接。

        符号链接不跟随：链接自身既不被当作源文件，也不会被递归进入，避免
        越界到项目外和目录循环。

        Args:
            path (str): 当前遍历到的路径。
        """
        if os.path.islink(path) or _is_excluded(
                root, path, patterns, fixed_dirs):
            return
        if os.path.isfile(path):
            if path.endswith(_SOURCE_SUFFIX_TUPLE):
                _add_file(path)
            return
        if not os.path.isdir(path):
            return
        for entry in _sorted_entries(path):
            _walk(entry)

    for target in cfg["paths"]:
        if not is_within(root, target):
            raise StandardizeError(
                "path is outside project root: {0}".format(target))
        if os.path.isdir(target):
            _walk(target)
        elif os.path.isfile(target):
            _walk(target)
        else:
            raise StandardizeError("path does not exist: {0}".format(target))
    return sorted(found)
