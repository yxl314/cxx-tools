# -*- coding: utf-8 -*-
"""clean 路径的边界检查与清理目标计算。路径基础函数在 common.paths。"""

import os

from cxx_tools.common.pathmatch import expand_glob, has_glob
from cxx_tools.common.paths import is_within, resolve, same_path

from ..common import host
from ..common.errors import ConfigError


def _check_clean_path(path, real, root_real, source_dirs):
    """检查清理路径是否越过项目或源码边界。

    Args:
        path (str): 原始清理路径。
        real (str): 解析后的真实路径。
        root_real (str): 项目根目录真实路径。
        source_dirs (list[str]): 需要保护的源码目录真实路径列表。

    Raises:
        ConfigError: 路径越界、指向项目根或包含源码目录。
    """
    if not is_within(root_real, real):
        raise ConfigError('clean path is outside project root: {0}'.format(path))
    if same_path(real, root_real):
        raise ConfigError('refusing to clean project root: {0}'.format(path))
    rel = os.path.relpath(real, root_real)
    if ".git" in rel.split(host.path_sep()):
        raise ConfigError('refusing to clean git metadata: {0}'.format(path))
    # 清理目录不能包含源码目录。
    for source_real in source_dirs:
        if is_within(real, source_real):
            raise ConfigError('refusing to clean source directory: {0}'.format(path))


def resolve_clean_targets(raw_paths, root, source_dirs):
    """展开并校验所有清理目标。

    Args:
        raw_paths (list[str]): 配置中的清理路径列表，支持 glob。
        root (str): 项目根目录。
        source_dirs (list[str]): 需要保护的源码目录列表。

    Returns:
        list[str]: 去重后的清理目标。

    Raises:
        ConfigError: 清理路径为空或越过安全边界。
    """
    root_real = os.path.realpath(root)
    sources_real = [os.path.realpath(item) for item in source_dirs]
    result = []
    seen = set()
    for raw in raw_paths:
        if not raw:
            raise ConfigError("clean_paths entries must not be empty")
        absolute = resolve(root, raw)
        # 先看这个字面路径是否存在。存在就以它为准：`build[1]` 是合法目录名，
        # 当成 glob 会把 `build1` 删掉、真正要删的目录却留着——那是数据丢失。
        # 只有字面路径不存在时，才按 glob 展开。
        if os.path.lexists(absolute):
            candidates = [absolute]
        elif has_glob(absolute):
            candidates = expand_glob(absolute)
        else:
            candidates = [absolute]
        for path in candidates:
            real = os.path.realpath(path)
            _check_clean_path(path, real, root_real, sources_real)
            key = os.path.normcase(real)
            if key in seen:
                continue
            seen.add(key)
            result.append(path)
    return result
