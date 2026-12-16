# -*- coding: utf-8 -*-
"""预检与打包计划：不构建、不创建 staging 的只读判定。

配置与路径规则（源码目录、构建系统入口、交叉工具链/sysroot、Qt 目录、额外
文件目标）与真实运行共用：:func:`validate_paths` 也会在 ``run()`` /
``list_package()`` 开始前调用，配置或路径错误因此在创建 ``dist`` 和工作目录
之前就以 ``ConfigError`` 报出。外部工具是否可用只在 ``--check-config`` /
``--dry-run`` 中检查：预编译入口（``[build].no_build = true``）的链接方式现在就能从
ELF 动态段读出，给出确定结论；构建模式的产物尚未生成，静态与动态链接产物
需要的工具不同，预检只警告、不硬失败，运行期再按实际产物判定并明确报错。
Windows 上不要求 readelf/ldd/patchelf，改为检查 windeployqt 与格式支持；
macOS 上同样不要求 readelf/ldd/patchelf，改为检查 install_name_tool、
hdiutil（请求 dmg 时）与格式支持。

本模块内部使用，不属于公开 API。
"""

import os
import shutil

from ..common import host
from .deps.collector import is_system_library
from .deps.elf import has_dynamic_section, is_elf_executable, read_needed
from .deps.macho import is_macho_executable
from .deps.pe import is_pe_executable
from .deps.windows import search_directories
from ..common.errors import ConfigError
from ..common.preflight import require_tool
from .formats import MACOS_FORMATS, WINDOWS_FORMATS
from .layout import (cmake_install_prefix_override, configured_arch,
                     configured_install_prefix, detect_system, find_cmake,
                     find_make, find_qmake, find_windeployqt, install_mode,
                     package_names, planned_arch, qmake_project_file,
                     readelf_command, resolve_install_prefix,
                     validate_install_prefix)
from .stage.stager import validate_extra
from ..common.log import log, warn


def validate(config, formats, no_build, *, commands):
    """校验配置、路径和工具，不构建、不创建 staging。

    供 ``--check-config`` 使用：先做与真实运行共用的路径校验，再检查本次
    需要的工具是否可用。

    Args:
        config (Config): 项目配置。
        formats (list[str]): 本次要生成的包格式。
        no_build (bool): 为 True 时使用 ``[build] binary`` 预编译二进制。
        commands (CommandPort): 预检要执行查询命令（readelf/qmake）时使用
            的命令端口。

    Raises:
        ConfigError: 配置、路径或所需外部工具不满足。
    """
    validate_paths(config, no_build)
    _validate_tools(config, formats, no_build, commands)


def validate_paths(config, no_build):
    """只校验配置与路径，不查询外部工具，也不修改文件系统。

    ``run()`` / ``list_package()`` 在创建工作目录前调用本函数，与
    ``--check-config`` 的路径部分使用同一批规则函数：构建系统识别、
    ``.pro`` 选择、交叉路径、Qt 目录和额外文件解析都取自 build/layout/
    stage，不另写一套。

    Args:
        config (Config): 项目配置。
        no_build (bool): 为 True 时校验 ``[build] binary`` 预编译入口。

    Raises:
        ConfigError: 配置或路径不满足。
    """
    # 安装策略与前缀是纯配置判定：放在最前面，拼写错误/非法路径在创建
    # dist 和工作目录之前就报出，与真实运行共用同一批规则函数。
    install_mode(config)
    validate_install_prefix(config)
    override = cmake_install_prefix_override(config)
    if override:
        # 构建器会用 --install --prefix 覆盖该参数；预编译入口下则完全
        # 不执行 cmake。两种情况都不应静默接受一个不会生效的选项。
        raise ConfigError(
            "[build] cmake_args must not override CMAKE_INSTALL_PREFIX "
            "(%s); use [build] install_prefix instead" % override)
    if host.is_windows() and config.get_bool("cross", "enabled"):
        raise ConfigError(
            "[cross].enabled is not supported on Windows; "
            "Windows packages are always native")
    if no_build:
        _prebuilt_binary(config)
    else:
        _validate_build_paths(config)
    _validate_common_paths(config)


def _prebuilt_binary(config):
    """校验预编译二进制入口。

    Args:
        config (Config): 项目配置。

    Returns:
        str: 已校验的二进制路径。

    Raises:
        ConfigError: 未配置 binary、文件不存在或不是 ELF/PE 可执行文件。
    """
    binary = config.path("build", "binary", "")
    if not binary:
        raise ConfigError("build.no_build=true requires [build] binary")
    if not os.path.isfile(binary):
        raise ConfigError("build.binary not found: %s" % binary)
    # 预编译入口必须真的是本平台的可执行格式：run() 在 staging 之后会对
    # 格式不符直接失败，预检放行就成了"预检通过、构建必失败"。
    if host.is_windows():
        if not is_pe_executable(binary):
            raise ConfigError(
                "build.binary is not a PE executable (EXE, not DLL): %s"
                % binary)
    elif host.is_macos():
        if not is_macho_executable(binary):
            raise ConfigError(
                "build.binary is not a Mach-O executable (MH_EXECUTE) or "
                "lacks the executable bit: %s" % binary)
    elif not is_elf_executable(binary):
        raise ConfigError(
            "build.binary is not an executable ELF (EXE/PIE, not a shared "
            "library) or lacks the executable bit: %s" % binary)
    return binary


def _prebuilt_needs_patchelf(config, readelf, commands):
    """判断预编译入口运行时是否需要 patchelf。

    Args:
        config (Config): 项目配置。
        readelf (str): readelf 命令。
        commands (CommandPort): 执行 readelf 的命令端口。

    Returns:
        bool: 二进制自带非系统动态库时需要 patchelf。

    Raises:
        ConfigError: 预编译二进制入口不合法。
    """
    binary = _prebuilt_binary(config)
    if not has_dynamic_section(binary):
        return False
    needed = read_needed(binary, readelf, commands=commands)
    return any(not is_system_library(name) for name in needed)


def _validate_build_paths(config):
    """校验构建模式所需的源码目录、构建系统和入口，不查询外部工具。

    Args:
        config (Config): 项目配置。

    Raises:
        ConfigError: 源码目录、构建系统或入口文件不满足。
    """
    source = config.path("build", "source", ".")
    if not os.path.isdir(source):
        raise ConfigError("build.source is not a directory: %s" % source)
    system = detect_system(config)
    if system == "cmake":
        if not os.path.isfile(os.path.join(source, "CMakeLists.txt")):
            raise ConfigError("CMakeLists.txt not found in %s" % source)
    else:
        # .pro 缺失或有歧义属于配置问题；构建阶段用的是同一个判定函数。
        qmake_project_file(config, source)
        if configured_install_prefix(config):
            raise ConfigError(
                "[build] install_prefix is not supported for qmake; qmake "
                "uses INSTALL_ROOT/staging only")


def _validate_common_paths(config):
    """校验与构建方式无关的路径：输出目录、交叉路径、Qt 目录、额外文件。

    Args:
        config (Config): 项目配置。

    Raises:
        ConfigError: 路径或额外文件配置不满足。
    """
    out_dir = config.path("package", "out_dir", "dist")
    if os.path.lexists(out_dir) and not os.path.isdir(out_dir):
        raise ConfigError("[package] out_dir is not a directory: %s" % out_dir)

    qt_enabled = config.get_choice("qt", "enabled") != "false"
    if host.is_windows():
        # Windows 的交叉启用已在 validate_paths 开头拒绝；这里只校验
        # Qt 平台路径。
        if qt_enabled:
            prefix = config.path("qt", "prefix", "")
            if prefix and not os.path.isdir(prefix):
                raise ConfigError("qt.prefix is not a directory: %s" % prefix)
            # qmldir 只在 Windows 上作为 windeployqt --qmldir 的输入生效；
            # 配错与其等 windeployqt 在构建之后才失败，不如在写 dist/工作
            # 目录之前就按路径错误报出。POSIX 上该键不生效，因此不做存在性
            # 校验，跨平台复用的配置不会在另一个宿主上被误拒。
            qml_source = config.path("qt", "qmldir", "")
            if qml_source and not os.path.isdir(qml_source):
                raise ConfigError(
                    "qt.qmldir is not a directory: %s" % qml_source)
        # Windows 包是自包含 staging：安装前缀由工具决定并靠 DESTDIR 收编。
        # cmake_args 覆盖在 _validate_build_paths 中已统一拒绝。
    else:
        if config.get_bool("cross", "enabled"):
            toolchain = config.path("cross", "toolchain", "")
            if toolchain and not os.path.isfile(toolchain):
                raise ConfigError("cross.toolchain not found: %s" % toolchain)
            sysroot = config.path("cross", "sysroot", "")
            if sysroot and not os.path.isdir(sysroot):
                raise ConfigError(
                    "cross.sysroot is not a directory: %s" % sysroot)
        if qt_enabled:
            for key in ("prefix", "plugins", "translations"):
                value = config.path("qt", key, "")
                if value and not os.path.isdir(value):
                    raise ConfigError(
                        "qt.%s is not a directory: %s" % (key, value))

    validate_extra(config)


def _validate_tools(config, formats, no_build, commands):
    """校验本次运行需要的外部工具。

    Args:
        config (Config): 项目配置。
        formats (list[str]): 本次要生成的包格式。
        no_build (bool): 为 True 时按预编译入口的链接方式判断工具需求；
            为 False 时构建产物尚未生成，缺动态链接工具只警告。
        commands (CommandPort): 查询动态依赖或 windeployqt 时的命令端口。

    Raises:
        ConfigError: 所需外部工具不可用。
    """
    if host.is_windows():
        _validate_windows_tools(config, formats, no_build, commands)
        return
    if host.is_macos():
        _validate_macos_tools(config, formats, no_build)
        return
    _validate_elf_tools(config, no_build, commands)
    _validate_format_tools(formats)


def _validate_elf_tools(config, no_build, commands):
    """校验 Linux 上 ELF 依赖工具的外部工具需求。

    构建模式下架构识别始终需要 readelf，除非配置了显式 ``[package].arch``；
    ldd/patchelf 是否真的需要取决于产物是否动态链接，因此缺这两个工具时
    只在预检阶段警告，构建后按实际产物的 ``.dynamic`` 段判定。预编译入口
    （``[build].no_build = true``）能立即读取动态段，按同一规则给出确定结论。

    Args:
        config (Config): 项目配置。
        no_build (bool): 为 True 时使用预编译入口，产物已知。
        commands (CommandPort): 读取预编译入口动态依赖时的命令端口。

    Raises:
        ConfigError: 预编译入口是动态链接的，而所需工具不可用。
    """
    readelf = readelf_command(config)
    cross = config.get_bool("cross", "enabled")
    if not no_build:
        _require_build_tools(config)
        has_readelf = shutil.which(readelf) is not None
        max_glibc = config.get("package", "max_glibc")
        if not has_readelf and (configured_arch(config) is None or max_glibc):
            # 构建模式虽然还没产物，但架构识别在打包阶段一定需要 readelf；
            # 设置 max_glibc 时还必须审计版本需求。显式 [package].arch 只能
            # 跳过架构识别，不能跳过 GLIBC 审计。
            raise ConfigError(
                "readelf not found: %s; required to %s (set [package] arch to "
                "skip architecture detection)" % (
                    readelf,
                    "audit GLIBC requirements for dynamic ELF files"
                    if max_glibc else
                    "determine target architecture"))
        missing = []
        if not has_readelf:
            missing.append(readelf)
        if not cross and not shutil.which("ldd"):
            missing.append("ldd")
        if not shutil.which("patchelf"):
            missing.append("patchelf")
        if missing:
            # 动态产物的依赖收集还需要 readelf/ldd/patchelf；
            # 静态产物不需要 ldd/patchelf，readelf 只为可能出现的
            # 动态依赖兜底。构建后按实际产物判定，缺工具时给明确错误。
            warn("build-mode preflight: missing %s; static products do not "
                 "need the dynamic-link tools, dynamically linked products "
                 "will be checked after build and fail with an explicit "
                 "error if required" % ", ".join(missing))
        return
    binary = _prebuilt_binary(config)
    dynamic = has_dynamic_section(binary)
    if not dynamic:
        log("static prebuilt binary: no dynamic dependencies")
    if not shutil.which(readelf):
        # 静态入口没有动态依赖，但仍要 readelf 识别架构；配置了显式架构
        # 时连这一步也跳过。
        if dynamic or configured_arch(config) is None:
            raise ConfigError(
                "readelf not found: %s; required to %s (set [package] arch to "
                "skip architecture detection)" % (
                    readelf,
                    "inspect dynamic dependencies"
                    if dynamic else "determine target architecture"))
    if dynamic:
        if not cross and not shutil.which("ldd"):
            # 交叉模式不执行目标程序，不需要 ldd。
            raise ConfigError("ldd not found")
        if _prebuilt_needs_patchelf(config, readelf, commands):
            if not shutil.which("patchelf"):
                raise ConfigError(
                    "patchelf not found; required to set RPATH on bundled "
                    "ELF files")


def _validate_windows_tools(config, formats, no_build, commands):
    """校验 Windows 打包需要的外部工具。

    Windows 不需要 readelf/ldd/patchelf：依赖由纯 Python PE 解析完成。
    需要 cmake/qmake 构建工具、受支持的包格式，以及（配置了 Qt 时）
    windeployqt。

    Args:
        config (Config): 项目配置。
        formats (list[str]): 本次要生成的包格式。
        no_build (bool): 为 True 时使用预编译二进制，不需要构建工具。
        commands (CommandPort): 解析 windeployqt 时的命令端口。

    Raises:
        ConfigError: 所需外部工具不可用，或包格式在 Windows 上不支持。
    """
    if not no_build:
        _require_build_tools(config)
    for fmt in formats:
        if fmt not in WINDOWS_FORMATS:
            raise ConfigError(
                "package format '%s' is not supported on Windows; use %s"
                % (fmt, " or ".join(WINDOWS_FORMATS)))
    enabled = config.get_choice("qt", "enabled")
    if enabled == "false":
        return
    hint = (config.get("qt", "windeployqt") or
            config.path("qt", "prefix", ""))
    if hint and not find_windeployqt(config, commands=commands):
        raise ConfigError(
            "windeployqt not found; set [qt] windeployqt or [qt] prefix")


def _validate_macos_tools(config, formats, no_build):
    """校验 macOS 打包需要的工具与格式。

    macOS 的依赖闭包是纯 Python Mach-O 解析 + 系统自带的
    ``install_name_tool``；不需要 readelf/ldd/patchelf。

    Args:
        config (Config): 项目配置。
        formats (list[str]): 本次要生成的包格式。
        no_build (bool): 为 True 时使用预编译二进制，不需要构建工具。
    """
    if config.get_bool("cross", "enabled"):
        raise ConfigError(
            "[cross].enabled is not supported on macOS; "
            "macOS packages are native Mach-O only")
    if not no_build:
        _require_build_tools(config)
    for fmt in formats:
        if fmt not in MACOS_FORMATS:
            raise ConfigError(
                "package format '%s' is not supported on macOS; use %s"
                % (fmt, " or ".join(MACOS_FORMATS)))
    if "dmg" in formats and not shutil.which("hdiutil"):
        raise ConfigError("hdiutil not found; cannot build dmg")
    if not shutil.which("install_name_tool"):
        raise ConfigError(
            "install_name_tool not found; required to bundle Mach-O "
            "dependencies")


def _require_build_tools(config):
    """要求当前构建系统所需的 cmake/qmake 与 make 可用。

    Args:
        config (Config): 项目配置。

    Raises:
        ConfigError: cmake/qmake/make 不可用。
    """
    system = detect_system(config)
    if system == "cmake":
        require_tool(find_cmake(config), "cmake", ConfigError)
        return
    require_tool(find_qmake(config), "qmake", ConfigError)
    require_tool(find_make(config), "make", ConfigError)


def _validate_format_tools(formats):
    """要求请求的包格式所需的打包工具可用。

    Args:
        formats (list[str]): 本次要生成的包格式。

    Raises:
        ConfigError: deb/rpm 所需的工具不可用。
    """
    if host.is_windows():
        for fmt in formats:
            if fmt not in WINDOWS_FORMATS:
                raise ConfigError(
                    "package format '%s' is not supported on Windows; "
                    "use %s" % (fmt, " or ".join(WINDOWS_FORMATS)))
        return
    for fmt in formats:
        if fmt == "deb":
            if not shutil.which("dpkg-deb"):
                raise ConfigError("dpkg-deb not found; cannot build deb")
            if not shutil.which("fakeroot"):
                # 不是错误：fakeroot 可选，缺了也能打。预检与打包必须给同
                # 一个结论，否则能打包的机器被拦下来。
                warn("fakeroot not found; deb will be built without it")
        elif fmt == "rpm":
            if not shutil.which("rpmbuild"):
                raise ConfigError("rpmbuild not found; cannot build rpm")


def print_plan(config, formats, no_build, jobs, install_dir, *, commands):
    """打印解析后的打包计划，不创建任何文件。

    Args:
        config (Config): 项目配置。
        formats (list[str]): 本次要生成的包格式。
        no_build (bool): 为 True 时使用预编译二进制。
        jobs (int): 构建并行度。
        commands (CommandPort): 解析 windeployqt 时的命令端口。
        install_dir (str): 目标机安装目录（已由门面校验并规范化）；
            Windows 上为空字符串，表示 staging 根目录。

    Raises:
        ConfigError: 构建系统无法识别，或配置值不合法。
    """
    source = config.path("build", "source", ".")
    system = "prebuilt" if no_build else detect_system(config)
    arch = configured_arch(config) or "<target-arch>"
    out_dir = config.path("package", "out_dir", "dist")
    log("plan project=%s version=%s" % (config.name, config.version))
    log("plan install_dir=%s out_dir=%s formats=%s arch=%s" % (
        install_dir or "(staging root)", out_dir, ",".join(formats), arch))
    log("plan build=%s source=%s build_dir=%s target=%s jobs=%s" % (
        system, source,
        config.path("build", "build_dir", "build"),
        config.get("build", "target") or config.name,
        jobs))
    if no_build:
        log("plan binary=%s" % config.path("build", "binary", ""))
    else:
        log("plan install=%s install_prefix=%s" % (
            install_mode(config),
            resolve_install_prefix(config, install_dir) or
            "(cmake default)"))
    if host.is_windows():
        log("plan dependencies=PE imports+windeployqt qt=%s" % (
            config.get_choice("qt", "enabled")))
        log("plan windeployqt=%s" % (
            find_windeployqt(config, commands=commands) or "not found"))
        log("plan dll_search=%s" % (
            os.pathsep.join(search_directories(config)) or "none"))
    else:
        dependencies = ("readelf" if config.get_bool("cross", "enabled")
                        else "readelf+ldd")
        log("plan dependencies=%s qt=%s max_glibc=%s" % (
            dependencies, config.get_choice("qt", "enabled"),
            config.get("package", "max_glibc") or "none"))
    # 工作目录每次运行独占（带随机后缀），dry-run 不创建它，只能报出形状而
    # 不是确定路径；写死旧路径会是假话。
    log("plan staging=%s" % os.path.join(
        out_dir, ".cxx_pkg-work-<run>", "stage"))
    # 显式架构别名要按格式归一化（arm64 → tar 的 aarch64、x86_64 → deb 的
    # amd64），否则计划打印的包名与真实产物不一致；未配置时用占位符。
    for name in package_names(config, planned_arch(config), formats):
        log("plan package=%s" % os.path.join(out_dir, name))
