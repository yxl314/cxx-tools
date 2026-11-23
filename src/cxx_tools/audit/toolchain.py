# -*- coding: utf-8 -*-
"""构建环境校验：工具是否可用、目标是否配置。

注册表用它写检查项的 ``validate``，预检用它校验 ``build`` 子命令；两边问的是
同一套问题，答案因此不会相反。这些函数放在独立模块里，而不是注册表的私有
实现中：预检需要的是"工具在不在"，与"有哪些检查"无关。
"""

from __future__ import annotations

import os

from ..common import host
from .config import Config
from .config.model import LifecycleConfig
from .errors import ConfigError
from ..common.paths import is_absolute_path
from .process import which


def require_tool(name: str, label: str) -> None:
    """要求工具存在且可执行。

    Args:
        name (str): 可执行文件名或绝对路径。
        label (str): 错误信息里的用途说明。

    Raises:
        ConfigError: 名称为空，或工具不存在/不可执行。
    """
    if not name:
        raise ConfigError("{0} is empty".format(label))
    if is_absolute_path(name):
        if not (os.path.isfile(name) and os.access(name, os.X_OK)):
            raise ConfigError("{0} not found: {1}".format(label, name))
        return
    if which(name) is None:
        raise ConfigError("{0} not found: {1}".format(label, name))


def make_executable(cfg: Config) -> str:
    """返回本次构建/编译数据库生成使用的 make 命令。

    ``[tools].make`` 的缺省值是 ``"make"``（模板与文档保持简单）；Windows
    上缺省值换成平台实际实现（``host.default_make()``：mingw32-make → make
    → jom → nmake）。显式配置的其它值原样使用，由用户自己保证在 PATH 中。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        str: make 可执行文件名。
    """
    name = cfg.tools.make or "make"
    if name == "make" and host.is_windows():
        return host.default_make()
    return name


def require_target(cfg: Config, label: str, spec: LifecycleConfig) -> None:
    """要求运行型检查有可运行目标。

    Args:
        cfg (Config): 完整配置对象。
        label (str): 错误信息里的配置段名，例如 ``asan``。
        spec (LifecycleConfig): ASan 或 Valgrind 的配置段。

    Raises:
        ConfigError: 既没配 targets 也没有 project.target。
    """
    if spec.targets:
        return
    if not cfg.project.target:
        raise ConfigError(
            "{0} requires project.target or targets".format(label))


def require_run_env(cfg: Config, section: str,
                    spec: LifecycleConfig) -> None:
    """要求运行型检查所需的构建环境：target、编译器与构建工具。

    ASan/UBSan 与 Valgrind 都是"先构建可执行文件再运行"，构建环境的前置
    条件相同；``build`` 子命令也复用这一套判断，因此"预检能不能跑"与
    "构建能不能跑"不会给出相反结论。

    Args:
        cfg (Config): 完整配置对象。
        section (str): 配置段名，用于错误信息，例如 ``asan``、``valgrind``。
        spec (LifecycleConfig): 对应的 ASan 或 Valgrind 配置段。

    Raises:
        ConfigError: target 未配置，或编译器/构建工具不可用。
    """
    require_target(cfg, section, spec)
    require_tool(spec.compiler, section + ".compiler")
    require_build_tools(cfg, need_make=True)


def require_build_tools(cfg: Config, need_make: bool = False) -> None:
    """要求构建系统所需的工具可用。

    Args:
        cfg (Config): 完整配置对象。
        need_make (bool): qmake 工程是否还要求 make。

    Raises:
        ConfigError: 构建系统不受支持，或缺 cmake/qmake/make。
    """
    if cfg.project.build_system == "cmake":
        require_tool("cmake", "cmake")
        return
    if cfg.project.build_system == "qmake":
        require_tool(cfg.project.qmake, "qmake")
        if need_make:
            require_tool(make_executable(cfg), "make")
        return
    raise ConfigError(
        "unsupported build_system: {0}".format(cfg.project.build_system))
