# -*- coding: utf-8 -*-
"""clean 路径的边界检查、加载期校验与执行期展开。路径基础函数在 common.paths。

glob 目标不能在配置加载期冻结：门禁在 clean 之前运行，脚本常生成报告/
标记文件，加载期展开会把它们当成"不存在"而跳过。因此加载期只校验模式
本身（含当前匹配的边界），执行 clean 前再展开一次并复用同一套边界校验。
"""

import os

from cxx_tools.common.pathmatch import expand_glob, has_glob
from cxx_tools.common.paths import (is_within, path_key, resolve,
                                    safe_realpath, same_path)

from ..common.errors import ConfigError


#: Windows 扩展长度/设备路径前缀：``\\?\``（长路径）与 ``\\.\``（设备）。
#: 它们是合法路径写法，不是 UNC 共享；按 UNC 拒绝会提示错误的 ``net use``。
_EXTENDED_PATH_PREFIXES = ("\\\\?\\", "\\\\.\\", "//?/", "//./",
                           "\\\\?/", "\\\\./", "//?\\", "//.\\")


def is_unc_path(value):
    r"""判断路径是否为 Windows UNC 共享路径（``\\server\share\...``）。

    UNC 项目根下 CMake 的 ``try_compile`` 经 ``cmd.exe`` 启动会打印
    ``UNC paths are not supported`` 并失败（CI3-11）；根因在 cmake/cmd，
    cxx-ci 只能提前给出清晰错误。这里只做形态判断，是否生效由调用方按
    平台决定（POSIX 的 ``//path`` 是合法的实现定义路径）。

    只认 **``\\server\share`` 形态**：``\\?\C:\...``（扩展长度路径）与
    ``\\.\...``（设备路径）是合法写法，不能当 UNC 拒绝并提示 ``net use``
    （CI3-11 的误报）；只有服务器名没有共享名的半截路径也不算 UNC。

    Args:
        value (str | None): 配置里的路径值或已解析路径。

    Returns:
        bool: 是 ``\\server\share`` 形态的 UNC 路径时返回 True。
    """
    if not value:
        return False
    if not (value.startswith("\\\\") or value.startswith("//")):
        return False
    folded = value.casefold()
    if any(folded.startswith(prefix.casefold())
           for prefix in _EXTENDED_PATH_PREFIXES):
        return False
    rest = value[2:]
    parts = [part for part in rest.replace("/", "\\").split("\\") if part]
    return len(parts) >= 2


def _check_clean_path(path, real, root_real, source_dirs, allowed_dirs):
    """检查清理路径是否越过项目或源码边界。

    Args:
        path (str): 原始清理路径。
        real (str): 解析后的真实路径。
        root_real (str): 项目根目录真实路径。
        source_dirs (list[str]): 需要保护的源码目录真实路径列表。
        allowed_dirs (list[str]): 允许清理的构建目录真实路径列表。

    Raises:
        ConfigError: 路径越界、指向项目根，或位于源码目录内部。
    """
    if not is_within(root_real, real):
        raise ConfigError('clean path is outside project root: {0}'.format(path))
    if same_path(real, root_real):
        raise ConfigError('refusing to clean project root: {0}'.format(path))
    rel = os.path.relpath(real, root_real)
    if ".git" in rel.split(os.sep):
        raise ConfigError('refusing to clean git metadata: {0}'.format(path))
    # 既不能清理源码目录的父目录，也不能清理源码目录内部的内容；否则
    # clean_paths 可以把 src/main.cpp 从源码树里删掉。构建目录通常位于
    # source_dir（甚至 root）内部，是允许的清理目标，单独放行。
    for source_real in source_dirs:
        if is_within(real, source_real):
            raise ConfigError(
                'refusing to clean source directory: {0}'.format(path))
        if is_within(source_real, real):
            # 只允许“清理目标位于构建目录内部/等于构建目录”。反向的
            # is_within(real, allowed_real) 会放行构建目录的父目录，例如
            # source_dir="."、build_dir="src/build"、clean_paths=["src"]
            # 时会连同源码一起删除。
            if any(is_within(allowed_real, real)
                   for allowed_real in allowed_dirs):
                continue
            raise ConfigError(
                'refusing to clean source directory contents: {0}'
                .format(path))


def _check_glob_scope(pattern, root_real, source_dirs, allowed_dirs):
    """校验无匹配的 glob 至少不能把范围指向项目根之外或源码内部。"""
    prefix = pattern
    for char in "*?[":
        prefix = prefix.split(char, 1)[0]
    prefix = prefix.rstrip("/\\")
    if not prefix:
        return
    prefix_real = safe_realpath(prefix, "clean_paths")
    if same_path(prefix_real, root_real):
        return
    _check_clean_path(prefix, prefix_real, root_real, source_dirs, allowed_dirs)


def _real_dirs(paths):
    """把目录列表解析为真实路径列表（去重前不做符号链接解析之外的变换）。

    含 NUL 等非法路径字符的配置值无法 realpath：这里统一转成
    :class:`ConfigError`（退出码 2），不让校验入口以 ValueError/traceback
    收场。
    """
    return [safe_realpath(item, "clean path") for item in paths]


def _validate_pattern(absolute, root_real, source_dirs, allowed_dirs):
    """校验一个清理模式及其当前匹配的边界。

    字面路径存在时按字面路径校验；不存在且含通配符时校验模式范围并逐一
    校验当前匹配；字面路径不存在时仍按 realpath（已存在父目录）校验，避免
    ``../outside`` 这类越界写法因为没有创建而绕过检查。
    """
    if os.path.lexists(absolute):
        candidates = [absolute]
    elif has_glob(absolute):
        candidates = expand_glob(absolute)
        if not candidates:
            _check_glob_scope(absolute, root_real, source_dirs, allowed_dirs)
            return
    else:
        candidates = [absolute]
    for path in candidates:
        _check_clean_path(path, safe_realpath(path, "clean path"),
                          root_real, source_dirs, allowed_dirs)


def _reject_recursive_glob(pattern):
    """拒绝 clean 模式里的 ``**``（递归 glob）。

    ``common.pathmatch.expand_glob`` 是 ``glob.glob(recursive=False)``：
    ``**`` 会被静默当成单段 ``*``，只删一层（清理目标少删、用户以为递归
    已生效）。与 ``test.executables`` 的口径一致，加载期直接报配置错误。

    Args:
        pattern (str): 已解析为绝对路径的清理模式。

    Raises:
        ConfigError: 模式里含 ``**``。
    """
    if "**" in pattern:
        raise ConfigError(
            "clean_paths does not support '**' (recursive glob): {0}".format(
                pattern))


def resolve_clean_patterns(raw_paths, root, source_dirs, allowed_dirs=()):
    """加载期：校验清理配置并返回绝对模式串（glob 不展开）。

    Args:
        raw_paths (list[str]): 配置中的清理路径列表，支持 glob。
        root (str): 项目根目录。
        source_dirs (list[str]): 需要保护的源码目录列表。
        allowed_dirs (list[str]): 允许清理的构建目录列表（通常传入 build 目录）。

    Returns:
        list[str]: 去重后的绝对清理模式（含 ``*?[`` 的保持未展开）。

    Raises:
        ConfigError: 清理路径为空或越过安全边界。
    """
    root_real = safe_realpath(root, "project root")
    sources_real = _real_dirs(source_dirs)
    allowed_real = _real_dirs(allowed_dirs)
    result = []
    seen = set()
    for raw in raw_paths:
        if not raw:
            raise ConfigError("clean_paths entries must not be empty")
        absolute = resolve(root, raw)
        _reject_recursive_glob(absolute)
        _validate_pattern(absolute, root_real, sources_real, allowed_real)
        # 去重键用 path_key（abspath + normcase，不解析符号链接）：两个指向
        # 同一目标的符号链接是两个不同的待删条目，不能按 realpath 合并。
        key = path_key(absolute)
        if key in seen:
            continue
        seen.add(key)
        result.append(absolute)
    return result


def expand_clean_targets(patterns, root, source_dirs, allowed_dirs=()):
    """执行期：把清理模式展开成本次实际要删除的目标。

    只返回当前存在的目标（clean 打印 skip）；glob 在当前没有匹配时返回空
    列表。每个匹配都复用加载期的边界校验，防止加载后出现的符号链接/glob
    匹配把删除范围带出构建目录或源码目录。

    Args:
        patterns (list[str]): 绝对清理模式（``resolve_clean_patterns`` 的结果）。
        root (str): 项目根目录。
        source_dirs (list[str]): 需要保护的源码目录列表。
        allowed_dirs (list[str]): 允许清理的构建目录列表。

    Returns:
        list[str]: 去重后的实际存在目标路径。

    Raises:
        ConfigError: 某个匹配越过安全边界。
    """
    root_real = safe_realpath(root, "project root")
    sources_real = _real_dirs(source_dirs)
    allowed_real = _real_dirs(allowed_dirs)
    result = []
    seen = set()
    for pattern in patterns:
        if not pattern:
            raise ConfigError("clean_paths entries must not be empty")
        absolute = resolve(root, pattern)
        _reject_recursive_glob(absolute)
        if os.path.lexists(absolute):
            # 字面路径存在时按字面处理：`build[1]` 是合法目录名，当 glob
            # 展开会删错目标。
            candidates = [absolute]
        elif has_glob(absolute):
            candidates = expand_glob(absolute)
        else:
            candidates = [absolute]
        for path in candidates:
            # 不存在（字面路径缺失或 glob 无匹配）也要做边界校验：越界写法
            # 不能因为“此刻没匹配”就静默放行；含 NUL 的路径同样在这里收敛
            # 成 ConfigError（不能让 --check-config 以 traceback 收场）。
            real = safe_realpath(path, "clean path")
            _check_clean_path(path, real, root_real, sources_real,
                              allowed_real)
            if not os.path.lexists(path):
                continue
            key = path_key(path)
            if key in seen:
                continue
            seen.add(key)
            result.append(path)
    return result
