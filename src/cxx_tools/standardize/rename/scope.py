# -*- coding: utf-8 -*-
"""改名流水线的作用域解析。

作用域回答三个问题：哪些 TU 参与导出、哪些文件允许被改写、哪些头文件
根本没有被任何 TU 包含。前两个决定 clang-tidy 的 ``--header-filter`` 与
合并阶段的越界判定；第三个只进报告，避免"看起来改完了，其实漏了一批
头文件"。
"""

import os
import re

from cxx_tools.common.compile_db.constants import DB_FILENAME
from cxx_tools.common.compile_db.database import (database_path,
                                                   load_database)
from cxx_tools.common.compile_db.entries import (entry_arguments,
                                                entry_directory,
                                                entry_include_dirs)
from cxx_tools.common.pathmatch import ExcludeMatcher
from cxx_tools.common.paths import is_within

from .. import pathkey
from ..errors import StandardizeError


# 预处理行里的 include 目标。只在原始文本上匹配：include 名字是字符串，
# 掩码后会变成空白，反而找不到。注释里的 include 会带来一条假边，只影响
# "未覆盖头文件"报告，不影响改名正确性。
_INCLUDE_RE = re.compile(
    r'^[ \t]*#[ \t]*include[ \t]*[<"](?P<name>[^>"]+)[>"]', re.MULTILINE)


def normalized(path):
    """返回用于比较的规范路径。

    clang-tidy 报出的路径可能带 ``./``、相对前缀或符号链接形式；作用域
    比较统一走 realpath，写文件时再回到原始拼写。

    Args:
        path (str): 任意路径拼写。

    Returns:
        str: 规范化后的绝对路径。
    """
    return os.path.realpath(os.path.abspath(path))


def _relative(root, path):
    """返回相对项目根的显示路径。

    Args:
        root (str): 项目根目录。
        path (str): 文件路径。

    Returns:
        str: 相对路径；不在项目内时原样返回。
    """
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return path


def _include_targets(path, include_dirs, root):
    """解析一个文件里的 include 目标。

    Args:
        path (str): 当前文件。
        include_dirs (set[str]): 编译参数里的 ``-I``/``-isystem`` 目录。
        root (str): 项目根目录；只接受项目内的目标。

    Returns:
        list[str]: 规范化后的被包含文件。
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            text = stream.read()
    except OSError:
        return []
    targets = []
    for match in _INCLUDE_RE.finditer(text):
        name = match.group("name")
        for base in [os.path.dirname(path), *sorted(include_dirs)]:
            candidate = normalized(os.path.join(base, name))
            if os.path.isfile(candidate) and is_within(root, candidate):
                targets.append(candidate)
                break
    return targets


def _collect_include_dirs(entries, database):
    """从编译数据库条目里收集头文件搜索目录。

    Args:
        entries (list[dict]): 编译数据库条目。
        database (str): 数据库所在目录。

    Returns:
        set[str]: 规范化后的 include 目录。
    """
    directories = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        arguments = entry_arguments(entry)
        if not arguments:
            continue
        base = str(entry_directory(entry, database_path(database)))
        for item in entry_include_dirs(arguments):
            directories.add(normalized(os.path.join(base, item)))
    return directories


def _header_filter(paths):
    """生成 clang-tidy 的 ``--header-filter`` 正则。

    这里统一返回 ``.*``，**不再**按配置路径拼绝对路径正则。原因是
    clang-tidy 报的头文件路径是"产生该诊断的 TU 编译命令里的拼写"：编译
    数据库用相对 ``file``/``directory`` 时（qmake/compiledb/bear 的常见
    产物，例如 ``directory=build`` + ``file=../src/main.cpp``），诊断路径
    是 ``../src/common.h``、``src/common.h`` 这类相对拼写，绝对路径正则
    永远匹配不到 → 诊断在 clang-tidy 端就被丢弃，头文件改名静默漏掉，
    重检同样被架空。

    真正的越界判定放在合并阶段 :func:`_scope_verdict`（按文件身份与
    ``Scope.file_keys`` 比对）和重检 :func:`verify.detect`（同样按身份
    过滤），所以 ``.*`` 粗放行不会改写工程外文件：工程外/系统头文件的
    修复会作为 "outside" 整组丢弃。

    Args:
        paths (list[str]): 已解析的配置路径；保留参数是为了让调用点与
            日志仍能拿到配置的路径集合，不参与正则生成。

    Returns:
        str: 正则表达式（``.*``）。
    """
    del paths
    return ".*"


class Scope(object):
    """一次改名运行的作用域。

    Attributes:
        root (str): 项目根目录。
        tus (list[str]): 参与导出的 TU（绝对路径，按路径排序）。
        files (set[str]): 允许改写的文件（规范化路径）。
        header_filter (str): clang-tidy 的头文件过滤正则。
        uncovered (list[str]): 没有被任何 TU 覆盖的源文件（显示路径）。
        include_dirs (set[str]): 编译参数里的头文件目录。
    """

    def __init__(self, root, tus, files, header_filter, uncovered,
                 include_dirs, matcher, excluded_dirs, database=None,
                 tu_directories=None):
        """初始化。

        Args:
            root (str): 项目根目录。
            tus (list[str]): TU 列表。
            files (set[str]): 允许改写的文件集合。
            header_filter (str): 头文件过滤正则。
            uncovered (list[str]): 未覆盖文件（显示路径）。
            include_dirs (set[str]): 头文件搜索目录。
            matcher (cxx_tools.common.pathmatch.ExcludeMatcher): 排除匹配器。
            excluded_dirs (list[str]): 构建/暂存/VCS 等固定排除目录。
            database (str | None): 编译数据库目录。
            tu_directories (dict[str, str] | None): TU 到编译工作目录的映射；
                修复里的相对路径先按 TU 的编译目录解析（clang-tidy 的
                ``../data/Foo.cpp`` 就是相对 ``directory`` 的拼写）。
        """
        self.root = root
        self.tus = tus
        self.files = files
        #: 作用域文件的身份键集合。macOS/Windows 大小写不敏感文件系统上，
        #: clang-tidy 报出的同一文件可能带不同大小写拼写；用 realpath 字符串
        #: 比对会把它误判成"作用域外"并整组丢弃修复。
        self.file_keys = frozenset(pathkey.file_key(path) for path in files)
        self.header_filter = header_filter
        self.uncovered = uncovered
        self.include_dirs = include_dirs
        self._matcher = matcher
        self._excluded_dirs = excluded_dirs
        self.database = database
        self.tu_directories = tu_directories or {}

    def contains(self, path):
        """按文件身份判断路径是否属于本次作用域（可改写的文件）。

        与 ``path in self.files`` 的区别：同一个文件的大小写变体/硬链接
        拼写也算属于作用域，避免大小写不敏感文件系统上把合法修复判成
        "作用域外"整组丢弃。

        Args:
            path (str): 文件路径。

        Returns:
            bool: 文件身份在 ``file_keys`` 中时返回 True。
        """
        return pathkey.file_key(path) in self.file_keys

    def excluded(self, path):
        """判断路径是否被配置（exclude）排除。

        Args:
            path (str): 文件路径。

        Returns:
            bool: 被配置排除时返回 True。
        """
        return self._matcher.matches(path)

    def generated(self, path):
        """判断路径是否落在构建/暂存/VCS 目录里。

        生成的文件（moc、autogen、qrc）会包含源码片段，clang-tidy 会在
        里面重复报同一批修复；它们由构建过程重新生成，跳过即可，不必
        当成"被排除的源码"告警。

        Args:
            path (str): 文件路径。

        Returns:
            bool: 属于生成目录时返回 True。
        """
        return any(is_within(item, path) for item in self._excluded_dirs)

    def display(self, path):
        """返回路径的显示形式。

        Args:
            path (str): 文件路径。

        Returns:
            str: 相对项目根的路径。
        """
        return _relative(self.root, path)


def build_scope(cfg, candidates, database):
    """构造改名作用域。

    Args:
        cfg (dict): 完整配置。
        candidates (list[str]): :func:`cxx_tools.standardize.discover.discover_files`
            发现的源文件。
        database (str): 编译数据库所在目录。

    Returns:
        Scope: 作用域。

    Raises:
        StandardizeError: 编译数据库不可读或没有可处理的 TU。
    """
    root = os.path.abspath(cfg["root"])
    entries = load_database(database) or []
    entries = [entry for entry in entries if isinstance(entry, dict)]
    matcher = ExcludeMatcher(root, list(cfg["exclude"]), component_names=True)
    excluded_dirs = [
        cfg["build_dir"], cfg["stage_dir"],
        os.path.join(root, ".git"),
        os.path.join(root, ".svn"),
        os.path.join(root, ".hg"),
    ]
    # 测试工程的构建目录默认是 <主 build_dir>-tests，不在主 build_dir 之下；
    # 启用 build 后生成 moc_*/qrc_*.cpp 等构建产物，不能当改名候选/未覆盖
    # 报告处理（与 discover.discover_files 的固定排除口径一致）。
    test_project = cfg.get("test_project") or {}
    test_build_dir = test_project.get("build_dir")
    if test_build_dir:
        excluded_dirs.append(test_build_dir)

    def excluded(path):
        """判断路径是否被配置或固定目录排除。

        Args:
            path (str): 文件路径。

        Returns:
            bool: 被排除时返回 True。
        """
        if matcher.matches(path):
            return True
        return any(is_within(item, path) for item in excluded_dirs)

    allowed = {}
    for path in candidates:
        key = normalized(path)
        if excluded(path):
            continue
        allowed[key] = path
    # 编译数据库里的拼写可能与发现阶段的拼写只有大小写不同（大小写不敏感
    # 文件系统上很常见）；按文件身份补一份索引，否则 TU 会被判成"不在
    # paths 内"，改名直接报没有可处理的翻译单元。
    allowed_by_identity = {}
    for path in allowed.values():
        allowed_by_identity.setdefault(pathkey.file_key(path), path)

    tus = []
    tu_directories = {}
    for entry in entries:
        file = entry.get("file")
        if not isinstance(file, str):
            continue
        # 编译数据库的 file 可以是相对路径（相对条目的 directory）；compiledb
        # 生成的 qmake 数据库就是 `../src/Foo.cpp` 这种形状。
        base = str(entry_directory(entry, database_path(database)))
        if not os.path.isabs(file):
            file = os.path.join(base, file)
        key = normalized(file)
        matched = allowed.get(key)
        if matched is None:
            matched = allowed_by_identity.get(pathkey.file_key(file))
        if matched is not None and os.path.isfile(matched):
            tus.append(matched)
            tu_directories[normalized(matched)] = base
    tus.sort(key=normalized)
    if not tus:
        raise StandardizeError(
            "no translation unit from {0} is inside the configured paths; "
            "rename needs compile arguments".format(
                os.path.join(database, DB_FILENAME)))

    include_dirs = _collect_include_dirs(entries, database)
    # include 图的"可达"按文件身份记录：同一头文件被不同大小写拼写 include
    # 时（大小写不敏感文件系统上很常见）仍是同一个文件，不能被误报成
    # "没有被任何 TU 覆盖"。
    reachable = set()
    pending = [normalized(path) for path in tus]
    while pending:
        current = pending.pop()
        identity = pathkey.file_key(current)
        if identity in reachable:
            continue
        reachable.add(identity)
        for target in _include_targets(current, include_dirs, root):
            if pathkey.file_key(target) not in reachable:
                pending.append(target)

    uncovered = sorted(
        _relative(root, path) for key, path in allowed.items()
        if pathkey.file_key(path) not in reachable)
    return Scope(root, tus, set(allowed), _header_filter(cfg["paths"]),
                 uncovered, include_dirs, matcher, excluded_dirs,
                 database=database, tu_directories=tu_directories)
