# -*- coding: utf-8 -*-
"""排除路径的模式匹配与通配展开。"""

import fnmatch
import glob
import os
import posixpath
from typing import Iterable

from . import paths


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


def _fold(value: str, insensitive: bool) -> str:
    """按文件系统大小写语义折叠字符串。

    Args:
        value (str): 待折叠的文本（路径或模式）。
        insensitive (bool): 文件系统不区分大小写时折叠；否则原样返回。

    Returns:
        str: 折叠后的文本。
    """
    return value.casefold() if insensitive else value


def _is_under(absolute: str, pattern: str, insensitive: bool) -> bool:
    """判断绝对路径是否等于模式路径或位于其下。

    Args:
        absolute (str): 绝对路径。
        pattern (str): 绝对模式路径。
        insensitive (bool): 文件系统是否不区分大小写。

    Returns:
        bool: 相等或位于其下时返回 True。
    """
    folded = _fold(absolute, insensitive)
    folded_pattern = _fold(os.path.abspath(pattern), insensitive)
    return (folded == folded_pattern
            or folded.startswith(folded_pattern + os.sep))


def _normalize_pattern(pattern: str) -> str:
    """归一化相对排除模式，让等价写法命中同一路径。

    ``./build``、``src/./gen``、``src//gen``、``build//`` 都是标准相对路径
    写法，但直接拿原字符串比较永远匹配不上；统一按 POSIX 规则做词法归一
    （去掉 ``.`` 段与重复/末尾分隔符），前导 ``/`` 也在这里去掉（根锚定）。

    Args:
        pattern (str): 已把分隔符统一为 ``/`` 的模式。

    Returns:
        str: 裸相对模式；空模式（``""``、``"."``、``"/"``）返回空串。
    """
    normalized = posixpath.normpath(pattern).strip("/")
    if normalized in ("", "."):
        return ""
    return normalized


def _match_glob_segments(pattern_parts: list[str],
                         path_parts: list[str]) -> bool:
    """逐段匹配 glob 模式与路径片段。

    与 shell ``glob`` 一致：``*``、``?``、``[...]`` 只在单个路径段内匹配，
    不跨 ``/``；``**`` 段匹配零到多段（对应 ``expand()`` 的
    ``glob.glob(..., recursive=True)``）。

    Args:
        pattern_parts (list[str]): 已折叠、按 ``/`` 切分的模式片段。
        path_parts (list[str]): 已折叠、按 ``/`` 切分的路径片段。

    Returns:
        bool: 模式完整匹配这些路径片段时返回 True。
    """
    if not pattern_parts:
        return not path_parts
    head = pattern_parts[0]
    if head == "**":
        return any(
            _match_glob_segments(pattern_parts[1:], path_parts[index:])
            for index in range(len(path_parts) + 1))
    if not path_parts:
        return False
    if not fnmatch.fnmatchcase(path_parts[0], head):
        return False
    return _match_glob_segments(pattern_parts[1:], path_parts[1:])


def _matches_glob(folded: str, folded_pattern: str) -> bool:
    """判断已折叠路径是否命中 glob 模式或其某个祖先目录。

    ``folded`` 与 ``folded_pattern`` 都应是已经按文件系统大小写语义折叠、
    并用 ``/`` 分隔的字符串。含 ``/`` 的 glob 按根锚定的 shell glob 语义
    逐段匹配：``*`` 不跨目录分隔符，``**`` 跨任意层；路径本身或它的某个
    祖先目录完整命中模式即返回 True。这与 :meth:`ExcludeMatcher.expand` 的
    ``glob.glob`` 是同一套语义（绝对模式从根开始锚定）。

    Args:
        folded (str): 已折叠的路径。
        folded_pattern (str): 已折叠的 glob 模式。

    Returns:
        bool: 路径本身或它的某个祖先目录命中模式时返回 True。
    """
    path_parts = folded.split("/")
    pattern_parts = folded_pattern.split("/")
    for end in range(1, len(path_parts) + 1):
        if _match_glob_segments(pattern_parts, path_parts[:end]):
            return True
    return False


class ExcludeMatcher:
    """按配置中的排除模式判断路径是否被排除。

    模式规则：

    - 绝对路径：匹配该路径及其下的内容。项目根外的前导 ``/`` 写法有歧义
      （``/build`` 既是合法绝对路径，也常被写成"项目根下的 build"）：该绝对
      路径真实存在（字面路径存在，或 glob 当前能展开出路径）时按绝对路径
      处理，否则按"项目根锚定"的相对写法处理（``/build`` ≡ ``build``）；
    - 含 ``*``、``?``、``[`` 的 glob：按 shell glob 语义匹配相对路径，也
      匹配其祖先目录（``*``/``?`` 不跨 ``/``，``**`` 跨任意层；与
      :meth:`expand` 的 ``glob.glob`` 口径一致）；不含 ``/`` 的 glob 匹配
      任意层级的同名目录/文件；
    - 含 ``/`` 的相对路径：匹配该路径及其下的内容；
    - 不含 ``/`` 的普通名称：``component_names=True`` 时匹配任意层级的
      同名目录/文件，否则只匹配项目根下的同名路径。

    相对模式先做词法归一化，``./build``、``src/./gen``、``src//gen``、
    ``build/`` 与 ``build``/``src/gen`` 等价（尾随 ``/`` 只表达"按路径而不是
    裸名称处理"的意图）。项目根内的绝对路径始终按绝对路径匹配自身及子树；
    ``expand()`` 对根外真实存在的绝对模式返回该绝对路径本身，不会改写成
    项目根下的伪路径。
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
        # 文件系统大小写语义（macOS 默认 APFS 不敏感）在构造时探测一次并
        # 缓存：matches 对每个文件都要调用，不能在那里做探测/临时文件操作。
        self._case_insensitive = paths.is_case_insensitive(self.root)
        # 每条模式按"绝对路径"还是"相对/根锚定"语义处理只取决于项目根与
        # 文件系统当前状态，构造时判定一次（matches 对每个文件都要调用，
        # 不能在那里做 glob 探测）。
        self._absolute_patterns = frozenset(
            raw for raw in self.patterns
            if self._is_absolute_semantics(raw))

    def matches(self, path) -> bool:
        """判断路径是否命中任一排除模式。

        Args:
            path (str | os.PathLike): 相对项目根或绝对的路径。

        Returns:
            bool: 命中时返回 True。
        """
        if paths.is_absolute_path(str(path)):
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
            if raw in self._absolute_patterns:
                insensitive = self._case_insensitive
                if has_glob(text):
                    if _matches_glob(
                            _fold(_to_posix(absolute), insensitive),
                            _fold(text, insensitive)):
                        return True
                elif _is_under(absolute, raw, insensitive):
                    return True
                continue
            # 相对模式（含"根锚定"写法的前导 `/`）：归一化后再比对。
            pattern = _normalize_pattern(text)
            if not pattern:
                continue
            # 保留“这是路径而不是裸名称”的意图：generated/ 只匹配项目根下
            # 的 generated，不能退化成任意层级同名目录。
            path_like = "/" in text
            if not inside:
                continue
            if self._match(relative, pattern, path_like):
                return True
        return False

    def _is_under_root(self, value) -> bool:
        """判断绝对路径是否位于项目根内（含根目录本身）。

        Args:
            value (str | os.PathLike): 待判断的路径。

        Returns:
            bool: 位于项目根内时返回 True。
        """
        try:
            rel = os.path.relpath(os.path.abspath(str(value)), self.root)
        except ValueError:
            return False
        return not (rel == os.pardir or rel.startswith(os.pardir + os.sep))

    def _is_absolute_semantics(self, raw) -> bool:
        """判断模式是否按绝对路径语义处理（构造时判定一次）。

        项目根内的绝对路径（含 glob）保持绝对语义。POSIX 上根外前导 ``/``
        写法有歧义（``/build`` 既是合法绝对路径，又常被写成"项目根下的
        build"）：真实存在的（字面路径 ``lexists``，或 glob 当前能展开出
        路径）按绝对路径处理，否则按根锚定相对写法处理。Windows 盘符/UNC
        等非 POSIX 前导斜杠写法没有这种歧义，一律按绝对路径处理。

        Args:
            raw (str): 原始排除模式。

        Returns:
            bool: 按绝对路径语义处理时返回 True。
        """
        if not paths.is_absolute_path(raw):
            return False
        if self._is_under_root(raw):
            return True
        text = _to_posix(raw)
        if not (text.startswith("/") and not text.startswith("//")):
            return True
        if has_glob(text):
            return bool(glob.glob(raw, recursive=True))
        return os.path.lexists(os.path.abspath(str(raw)))

    def _match(self, relative: str, pattern: str,
               path_like: bool = False) -> bool:
        """判断相对路径是否匹配单个模式。

        glob 的语义与 :meth:`expand` 统一：不含 ``/`` 的 glob 匹配任意层级
        的同名目录/文件（``expand`` 用 ``root/**/pattern`` 展开）；含 ``/``
        的 glob 根锚定、逐段匹配，``*`` 不跨 ``/``、``**`` 跨任意层。
        """
        folded = _fold(relative, self._case_insensitive)
        folded_pattern = _fold(pattern, self._case_insensitive)
        if has_glob(pattern):
            if "/" not in folded_pattern:
                return any(fnmatch.fnmatchcase(part, folded_pattern)
                           for part in folded.split("/"))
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
        实际命中的路径。按绝对路径语义处理的模式（项目根内、或根外真实存在
        的绝对路径）返回其绝对路径本身，不会改写成项目根下的伪路径；根外
        不存在的前导 ``/`` 模式按根锚定解释，展开为项目根下的对应路径。

        Returns:
            list[str]: 排序后的绝对路径列表。
        """
        found: set[str] = set()
        for raw in self.patterns:
            literal = True
            text = _to_posix(raw)
            if raw in self._absolute_patterns:
                if has_glob(text):
                    literal = False
                    candidates = glob.glob(raw, recursive=True)
                else:
                    candidates = [raw]
            else:
                pattern = _normalize_pattern(text)
                if not pattern:
                    continue
                # 原始模式里的分隔符表达"按路径而不是裸名称"的意图（与
                # :meth:`matches` 的 ``path_like`` 判定同一口径）：``build/``、
                # ``./build``、``/build`` 词法归一化后都是 ``build``，但只能
                # 展开项目根下的 build，不能退化成任意层级的同名目录。否则
                # 交给外部工具的排除清单会与内部 ``matches`` 过滤不一致。
                path_like = "/" in text
                if has_glob(pattern):
                    literal = False
                    candidates = glob.glob(
                        os.path.join(self.root, pattern), recursive=True)
                    if "/" not in pattern:
                        candidates += glob.glob(
                            os.path.join(self.root, "**", pattern),
                            recursive=True)
                elif (not path_like and "/" not in pattern
                      and self.component_names):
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
