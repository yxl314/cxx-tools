# -*- coding: utf-8 -*-
"""构建环境校验：工具是否可用、目标是否配置。

注册表用它写检查项的 ``validate``，预检用它校验 ``build`` 子命令；两边问的是
同一套问题，答案因此不会相反。这些函数放在独立模块里，而不是注册表的私有
实现中：预检需要的是"工具在不在"，与"有哪些检查"无关。
"""

from ..common.compile_db.generate import make_tool_name
from .config.model import Config, build_section
from ..common.errors import ConfigError
from ..common.preflight import require_tool


def require_target(cfg: Config, label: str) -> None:
    """要求构建配置有明确的产物名。

    Args:
        cfg (Config): 完整配置对象。
        label (str): 错误信息里的配置段名，例如 ``asan``。

    Raises:
        ConfigError: 没有配置 ``project.target``。
    """
    if not cfg.project.target:
        raise ConfigError("{0} requires project.target".format(label))


def require_build_env(cfg: Config, section: str) -> None:
    """要求构建所需的编译器与构建工具。

    Args:
        cfg (Config): 完整配置对象。
        section (str): 配置段名，用于错误信息，例如 ``asan``。

    Raises:
        ConfigError: target 未配置，或编译器/构建工具不可用。
    """
    require_target(cfg, section)
    spec = build_section(cfg, section)
    require_tool(spec.compiler, section + ".compiler")
    require_build_tools(cfg, need_make=True)


def require_build_tools(cfg: Config, need_make: bool = False,
                        build_system: str = "") -> None:
    """要求构建系统所需的工具可用。

    Args:
        cfg (Config): 完整配置对象。
        need_make (bool): qmake 工程是否还要求 make。
        build_system (str): 要校验的构建系统；空串表示主工程的构建系统。
            独立测试工程可以用与主工程不同的构建系统。

    Raises:
        ConfigError: 构建系统不受支持，或缺 cmake/qmake/make。
    """
    build_system = build_system or cfg.project.build_system
    if build_system == "cmake":
        require_tool("cmake", "cmake")
        return
    if build_system == "qmake":
        require_tool(cfg.project.qmake, "qmake")
        if need_make:
            require_tool(make_tool_name(cfg.tools.make), "make")
        return
    raise ConfigError(
        "unsupported build_system: {0}".format(build_system))


def require_sanitizer_build_env(cfg: Config, section: str,
                                build_system: str = "") -> None:
    """要求某个 sanitizer 变体的构建环境可用（测试构建检查用）。

    与 :func:`require_build_env` 的区别：测试构建不指定 ``project.target``
    （测试目标由测试工程/主工程自己的构建入口决定），因此这里只校验编译器
    与构建工具。

    Args:
        cfg (Config): 完整配置对象。
        section (str): ``asan`` 或 ``ubsan``。
        build_system (str): 构建系统；空串表示主工程。

    Raises:
        ConfigError: 编译器或构建工具缺失。
    """
    spec = build_section(cfg, section)
    require_tool(spec.compiler, section + ".compiler")
    require_build_tools(cfg, need_make=True, build_system=build_system)
