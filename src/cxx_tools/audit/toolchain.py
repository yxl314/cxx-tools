# -*- coding: utf-8 -*-
"""构建环境校验：工具是否可用、目标是否配置。

注册表用它写检查项的 ``validate``，预检用它校验 ``build`` 子命令；两边问的是
同一套问题，答案因此不会相反。这些函数放在独立模块里，而不是注册表的私有
实现中：预检需要的是"工具在不在"，与"有哪些检查"无关。
"""

from ..common.compile_db.generate import make_tool_name
from .compilers import clang_only_sanitizer_flags, is_gcc_family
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


def require_compatible_build_flags(cfg: Config, section: str) -> None:
    """要求配置的编译器支持构建段里的 sanitizer 参数。

    ``[asan]`` 默认参数原本含 clang 专属的
    ``-fsanitize-address-use-after-return=always``：``compiler="g++"`` 时
    cmake 配置阶段必然失败，而旧预检只查编译器存在。默认参数现已按编译器
    家族条件化；这里兜住用户显式写出的 clang 专属参数，让 --check-config
    与运行期结论一致（都报配置错误）。

    Args:
        cfg (Config): 完整配置对象。
        section (str): 构建段名，``asan``/``ubsan``/``debug``。

    Raises:
        ConfigError: gcc 系编译器带 clang 专属 sanitizer 参数。
    """
    spec = build_section(cfg, section)
    # DebugConfig 没有 ldflags：用 getattr 保持三个构建段共用同一份校验。
    bad = clang_only_sanitizer_flags(
        spec.compiler,
        list(spec.cxxflags) + list(getattr(spec, "ldflags", ())))
    if not bad:
        return
    raise ConfigError(
        "{0}.compiler={1!r} 不支持 clang 专属 sanitizer 参数：{2}；"
        "请改用 clang 系编译器，或从 {0}.cxxflags/ldflags 删除这些参数".format(
            section, spec.compiler, ", ".join(bad)))


def require_supported_ubsan_checks(cfg: Config, section: str) -> None:
    """要求配置的编译器支持 ubsan 检查组。

    UBSan 的 ``checks`` 会拼成 ``-fsanitize=<group>``：g++/gcc 只支持
    ``undefined`` 组，``integer``/``implicit-conversion`` 等是 clang 扩展。
    旧预检只查编译器存在，g++ + 扩展组会到 cmake 配置阶段才失败；这里把
    结论提前成配置错误，与运行期一致。

    Args:
        cfg (Config): 完整配置对象。
        section (str): 构建段名（只有 ``ubsan`` 需要校验）。

    Raises:
        ConfigError: gcc 系编译器配置了非 ``undefined`` 的检查组。
    """
    if section != "ubsan":
        return
    spec = build_section(cfg, section)
    if not is_gcc_family(spec.compiler):
        return
    unsupported = [check for check in spec.checks if check != "undefined"]
    if unsupported:
        raise ConfigError(
            "ubsan.compiler={0!r} 不支持检查组 {1}；g++/gcc 只支持 "
            "checks = [\"undefined\"]，其余组需要 clang 系编译器".format(
                spec.compiler, ", ".join(unsupported)))


def require_build_env(cfg: Config, section: str) -> None:
    """要求构建所需的编译器与构建工具。

    Args:
        cfg (Config): 完整配置对象。
        section (str): 配置段名，用于错误信息，例如 ``asan``。

    Raises:
        ConfigError: target 未配置，或编译器/构建工具不可用。
    """
    require_target(cfg, section)
    require_compatible_build_flags(cfg, section)
    require_supported_ubsan_checks(cfg, section)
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
    require_compatible_build_flags(cfg, section)
    require_supported_ubsan_checks(cfg, section)
    spec = build_section(cfg, section)
    require_tool(spec.compiler, section + ".compiler")
    require_build_tools(cfg, need_make=True, build_system=build_system)
