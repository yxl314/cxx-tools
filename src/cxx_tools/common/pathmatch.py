# -*- coding: utf-8 -*-
"""排除路径的模式匹配与通配展开。"""

import fnmatch
import glob
import os
from typing import Iterable

from . import host


GLOB_CHARS = "*?["


def has_glob(pattern: str) -> bool:
    """判断模式是否包含 glob 通配符。

    Args:
        pattern (str): 路径模式。

    Returns:
        bool: 含 ``*``、``?`` 或 ``[`` 时返回 True。
    """
    return any(char in pattern for char in GLOB_CHARS)


def expand_glob(pattern: str) -> list[str]:
    """展开 glob 模式并返回排序后的匹配路径。

    Args:
        pattern (str): 绝对或相对 glob 模式。

    Returns:
        list[str]: 匹配路径；无匹配时为空列表。
    """
    return sorted(glob.glob(pattern))


def _to_posix(value: str) -> str:
    """把路径分隔符统一为 ``/``。"""
    return str(value).replace("\\", "/")


def _fold(value: str) -> str:
    """按文件系统大小写语义折叠字符串。"""
    return value.lower() if host.is_windows() else value


def _is_under(absolute: str, pattern: str) -> bool:
    """判断绝对路径是否等于模式路径或位于其下。"""
    folded = _fold(absolute)
    folded_pattern = _fold(os.path.abspath(pattern))
    return (folded == folded_pattern
            or folded.startswith(folded_pattern + os.sep))


def _matches_glob(folded: str, folded_pattern: str) -> bool:
    """判断已折叠路径是否命中 glob 模式或其祖先目录。

    ``folded`` 与 ``folded_pattern`` 都应是已经按文件系统大小写语义折叠、
    并用 ``/`` 分隔的字符串。

    Args:
        folded (str): 已折叠的路径。
        folded_pattern (str): 已折叠的 glob 模式。

    Returns:
        bool: 路径本身或它的某个祖先目录命中模式时返回 True。
    """
    if fnmatch.fnmatchcase(folded, folded_pattern):
        return True
    parts = folded.split("/")
    for index in range(1, len(parts)):
        if fnmatch.fnmatchcase("/".join(parts[:index]), folded_pattern):
            return True
    return False


class ExcludeMatcher:
    """按配置中的排除模式判断路径是否被排除。

    模式规则：

    - 绝对路径：匹配该路径及其下的内容；
    - 含 ``*``、``?``、``[`` 的 glob：匹配相对路径，也匹配其祖先目录；
    - 含 ``/`` 的相对路径：匹配该路径及其下的内容；
    - 不含 ``/`` 的普通名称：``component_names=True`` 时匹配任意层级的
      同名目录/文件，否则只匹配项目根下的同名路径。
    """

    def __init__(self, root, patterns: Iterable[str],
                 component_names: bool = False):
        """保存项目根与排除模式。

        Args:
            root (str | os.PathLike): 项目根目录。
            patterns (Iterable[str]): 排除模式列表。
            component_names (bool): 无斜杠普通名称是否匹配任意层级。
        """
        self.root = os.path.abspath(str(root))
        self.patterns = [str(item) for item in patterns
                         if str(item).strip()]
        self.component_names = component_names

    def matches(self, path) -> bool:
        """判断路径是否命中任一排除模式。

        Args:
            path (str | os.PathLike): 相对项目根或绝对的路径。

        Returns:
            bool: 命中时返回 True。
        """
        if os.path.isabs(str(path)):
            absolute = os.path.abspath(str(path))
        else:
            absolute = os.path.abspath(os.path.join(self.root, str(path)))
        try:
            rel = os.path.relpath(absolute, self.root)
        except ValueError:
            rel = None
        relative = _to_posix(rel) if rel is not None else ""
        inside = (rel is not None
                  and not (relative == os.pardir
                           or relative.startswith(os.pardir + "/")))
        for raw in self.patterns:
            text = _to_posix(raw)
            if os.path.isabs(raw):
                if has_glob(text):
                    if _matches_glob(_fold(_to_posix(absolute)), _fold(text)):
                        return True
                elif _is_under(absolute, raw):
                    return True
                continue
            pattern = text.strip("/")
            if not pattern:
                continue
            # 保留“这是路径而不是裸名称”的意图：generated/ 只匹配项目根下
            # 的 generated，不能退化成任意层级同名目录。
            path_like = (text.startswith("/") or text.endswith("/")
                         or "/" in pattern)
            if not inside:
                continue
            if self._match(relative, pattern, path_like):
                return True
        return False

    def _match(self, relative: str, pattern: str,
               path_like: bool = False) -> bool:
        """判断相对路径是否匹配单个模式。"""
        folded = _fold(relative)
        folded_pattern = _fold(pattern)
        if has_glob(pattern):
            return _matches_glob(folded, folded_pattern)
        if path_like or "/" in pattern:
            return (folded == folded_pattern
                    or folded.startswith(folded_pattern + "/"))
        if self.component_names:
            return folded_pattern in folded.split("/")
        return (folded == folded_pattern
                or folded.startswith(folded_pattern + "/"))

    def expand(self) -> list[str]:
        """把排除模式展开为绝对路径。

        字面模式（不含 glob）即使当前不存在也会返回，因为调用方要把它原样
        交给外部工具（例如 pmd 的 ``--exclude``）做匹配；glob 模式只返回
        实际命中的路径。

        Returns:
            list[str]: 排序后的绝对路径列表。
        """
        found: set[str] = set()
        for raw in self.patterns:
            literal = True
            if os.path.isabs(raw):
                if has_glob(_to_posix(raw)):
                    literal = False
                    candidates = glob.glob(raw, recursive=True)
                else:
                    candidates = [raw]
            else:
                pattern = _to_posix(raw).strip("/")
                if not pattern:
                    continue
                if has_glob(pattern):
                    literal = False
                    candidates = glob.glob(
                        os.path.join(self.root, pattern), recursive=True)
                    if "/" not in pattern:
                        candidates += glob.glob(
                            os.path.join(self.root, "**", pattern),
                            recursive=True)
                elif "/" not in pattern and self.component_names:
                    candidates = [os.path.join(self.root, pattern)]
                    candidates += glob.glob(
                        os.path.join(self.root, "**", pattern),
                        recursive=True)
                else:
                    candidates = [os.path.join(self.root, pattern)]
            for candidate in candidates:
                if literal or os.path.exists(candidate):
                    found.add(os.path.abspath(candidate))
        return sorted(found)
