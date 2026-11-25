# -*- coding: utf-8 -*-
"""配置路径的可用性校验：路径是否存在、构建目录是否落在项目内。

格式/类型校验在 parse.py；这里只回答"这份配置里的路径能不能用"。这些校验
由各检查的 ``validate``（registry）和 ``build`` 子命令的预检按需调用，因此
显式运行某个检查时只校验它自己依赖的路径，不会拿其他检查的路径拦路；
``check_build_dir`` 同时被构建器复用，保证真正写盘前还有一道同样的护栏。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from ...common.errors import ConfigError
from ...common.paths import is_within_real
from .model import Config


def check_project_root(cfg: Config) -> None:
    """要求项目根目录存在且是目录。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: 项目根目录不存在或不是目录。
    """
    if not cfg.project.root.is_dir():
        raise ConfigError(
            "project root is not a directory: {0}".format(cfg.project.root))


def require_paths(root: Path, items: Iterable[str], label: str) -> None:
    """要求每个相对 ``root`` 的配置路径都存在。

    Args:
        root (Path): 项目根目录。
        items (Iterable[str]): 相对项目根目录的路径。
        label (str): 错误信息里的路径类别，例如 ``source``。

    Raises:
        ConfigError: 任一相对路径不存在。
    """
    for item in items:
        path = root / item
        if not path.exists():
            raise ConfigError("{0} does not exist: {1}".format(label, path))


def require_project_file(cfg: Config) -> None:
    """要求项目入口文件存在。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: ``project.project_file`` 指向的文件不存在。
    """
    path = cfg.project.root / cfg.project.project_file
    if not path.is_file():
        raise ConfigError("project_file not found: {0}".format(path))


def check_build_dir(root: Path, path: Path, label: str) -> None:
    """校验构建目录位于项目根内且不等于项目根。

    构建目录是工具唯一会主动创建并写入的路径；落在项目根或仓库之外会把构建
    产物写进源码树或不受控的位置。预检用它拦截配置，构建器在建目录之前再用
    它兜底（例如绕过预检直接调用构建函数时）。

    Args:
        root (Path): 项目根目录。
        path (Path): 构建目录。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 目录越界或等于项目根。
    """
    resolved_root = root.resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError:
        raise ConfigError(
            "{0} is outside project root: {1}".format(label, path)) from None
    if resolved == resolved_root:
        raise ConfigError("{0} must not be project root".format(label))


def require_test_cwd(cfg: Config) -> None:
    """要求显式配置的 ``test.cwd`` 存在且是目录。

    未配置 ``test.cwd`` 时工作目录由框架/构建布局在运行期决定，这里不做校验。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: ``test.cwd`` 指向的路径不存在或不是目录。
    """
    cwd = cfg.test.cwd
    if cwd is not None and not cwd.is_dir():
        raise ConfigError("test.cwd is not a directory: {0}".format(cwd))


def require_test_project(cfg: Config) -> None:
    """校验独立测试工程的路径、构建目录与入口文件。

    ``[test_project]`` 的入口文件是配置的一部分：缺少入口无法构建，必须在
    预检阶段报配置错误（退出 2），而不是等到构建时才失败。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: 测试工程目录/构建目录不合法，或缺少入口文件。
    """
    test_project = cfg.test_project
    if test_project is None:
        return
    root = cfg.project.root
    source = test_project.source_dir
    if not source.is_dir():
        raise ConfigError(
            "test_project.source_dir is not a directory: {0}".format(source))
    if not is_within_real(str(root), str(source)):
        raise ConfigError(
            "test_project.source_dir is outside project root: {0}".format(
                source))
    check_build_dir(root, test_project.build_dir, "test_project.build_dir")
    if test_project.build_dir.resolve() == source.resolve():
        raise ConfigError(
            "test_project.build_dir must not be project root of the test "
            "project: {0}".format(test_project.build_dir))
    if not test_project.project_file:
        raise ConfigError(
            "test_project.project_file is required: set the test project "
            "entry file (no unique *.pro found in {0})".format(source))
    entry = source / test_project.project_file
    if not entry.is_file():
        raise ConfigError(
            "test_project project_file not found: {0}".format(entry))
