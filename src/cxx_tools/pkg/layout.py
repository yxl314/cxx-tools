# -*- coding: utf-8 -*-
"""命名、架构、构建系统与外部工具识别。

这些是"纯计算 + 少量文件探测"，不涉及编排，可以单独测试。
"""

import os
import shutil

from ..common.buildtools import BUILD_SYSTEMS
from ..common.compile_db.generate import make_tool_name
from ..common import host
from ..common.test_project import pro_files
from .deps.elf import ARCH_TRIPLES, machine_arch
from .deps.pe import machine_arch as pe_machine_arch
from .deps.macho import macho_arch, macho_architectures
from ..common.errors import ConfigError
from .errors import PackError
from ..common.paths import is_absolute_path, resolve
from ..common.process import split_args
from ..common.tools import resolve_tool


def install_path(stage_root, path):
    """把 staging 中的路径转换为目标机上的绝对安装路径。

    staging 根目录就是包的完整载荷，归档内路径、rpm 的 ``%files`` 条目、
    ``package.files``/``package.dirs`` 的额外安装路径与 ``--list`` manifest
    必须是同一套形式：以 ``/`` 开头、统一用正斜杠。三处各写一遍时，Windows
    宿主上的分隔符或前缀稍有不同就会让清单与实际包内容不一致。

    Args:
        stage_root (str): staging 根目录。
        path (str): staging 中的路径。

    Returns:
        str: 以 ``/`` 开头的安装路径。
    """
    return "/" + os.path.relpath(path, stage_root).replace(os.sep, "/")


def package_name(fmt, name, version, arch):
    """返回指定格式的包文件名。

    Args:
        fmt (str): 包格式名，取值见 ``cxx_tools.pkg.formats.FORMATS``。
        name (str): 项目名。
        version (str): 版本号。
        arch (tuple[str, str, str]): tar、deb、rpm 三套架构标识。

    Returns:
        str: 包文件名（不含输出目录）。
    """
    if fmt == "deb":
        return "%s_%s_%s.deb" % (name, version, arch[1])
    if fmt == "rpm":
        return "%s-%s-1.%s.rpm" % (name, version, arch[2])
    return "%s-%s-%s.%s" % (name, version, arch[0], fmt)


def package_names(config, arch, formats):
    """返回将要生成的包文件名列表。

    Args:
        config (Config): 项目配置。
        arch (tuple[str, str, str]): tar、deb、rpm 三套架构标识。
        formats (list[str]): 需要生成的包格式，按调用方已解析的顺序。

    Returns:
        list[str]: 与请求格式顺序一致的包文件名列表。
    """
    return [package_name(fmt, config.get("project", "name"), config.version, arch)
            for fmt in formats]


def detect_system(config):
    """识别构建系统，不执行构建。

    Args:
        config (Config): 项目配置。

    Returns:
        str: 配置值或自动识别出的 ``cmake`` / ``qmake``。

    Raises:
        ConfigError: 两种入口同时存在，或无法识别。
    """
    configured = config.get("build", "system").lower()
    if configured and configured != "auto":
        if configured not in BUILD_SYSTEMS:
            raise ConfigError(
                "unsupported build system: %s; choose cmake or qmake"
                % configured)
        return configured
    source = config.path("build", "source", ".")
    has_cmake = os.path.isfile(os.path.join(source, "CMakeLists.txt"))
    projects = pro_files(source)
    if has_cmake and projects:
        raise ConfigError(
            "both CMakeLists.txt and .pro found in %s; set [build] system"
            % source)
    if has_cmake:
        return "cmake"
    if projects:
        return "qmake"
    raise ConfigError("cannot detect build system; set [build] system")


def find_qmake(config):
    """解析 qmake 命令。

    查找顺序：``[build] qmake`` > ``[qt] prefix`` 下的 qmake > PATH 上
    的平台默认候选（Windows 依次探测 qmake6/qmake/qmake-qt5/qmake5）。
    构建、预检与 Qt 部署共用一份实现，避免三处对"qmake 在哪"给出不同答案。

    Args:
        config (Config): 项目配置。

    Returns:
        str: 可用的 qmake 路径；显式配置的命令不存在时原样返回该配置值
            （调用方仍需用 :func:`shutil.which` 确认可
            执行），完全没有候选时返回空字符串。
    """
    explicit = config.get("build", "qmake")
    if explicit:
        return shutil.which(explicit) or explicit
    prefix = config.path("qt", "prefix", "")
    if prefix:
        candidate = _first_file(
            os.path.join(prefix, "bin"),
            ("qmake.exe", "qmake6.exe", "qmake6", "qmake"))
        if candidate:
            return candidate
    return shutil.which(host.default_qmake()) or ""


def find_make(config):
    """解析 make 命令。

    Args:
        config (Config): 项目配置。

    Returns:
        str: ``[build] make``；空配置回退到平台默认 make。字面 ``make``
        在 Windows 上按平台实际实现映射（R3C-4：与 audit/standardize 同一
        语义，见 :func:`make_tool_name`）。
    """
    value = config.get("build", "make") or host.default_make()
    return make_tool_name(value)


def find_cmake(config):
    """解析 cmake 命令。

    Args:
        config (Config): 项目配置。

    Returns:
        str: 找到的可执行文件路径；显式空值按"未设置"处理，回退到 ``cmake``；
            找不到时返回命令名。
    """
    value = config.get("build", "cmake") or "cmake"
    return shutil.which(value) or value


def config_lib_dirs(config, section):
    """读取 ``[<section>] lib_dirs`` 并解析为绝对路径。

    相对路径按项目根目录解析；调用方（ELF/PE 依赖收集、计划输出）
    共用这一份规则，避免两处对"库目录在哪"给出不同答案。

    Args:
        config (Config): 项目配置。
        section (str): 配置段名。

    Returns:
        list[str]: 解析后的目录列表。
    """
    result = []
    for item in config.get_list(section, "lib_dirs"):
        result.append(resolve(config.root, item))
    return result


def unique_dirs(candidates):
    """按出现顺序保留存在的目录并去重。

    依赖收集（ELF 搜索目录、Windows DLL 搜索目录）都要做同一件事：候选目录
    可能来自配置、构建目录推导或 Qt 前缀，重复项会让搜索结果顺序不确定。

    Args:
        candidates (Iterable[str]): 候选目录列表。

    Returns:
        list[str]: 去重且存在的目录列表。
    """
    result = []
    for folder in candidates:
        if folder and os.path.isdir(folder) and folder not in result:
            result.append(folder)
    return result


def find_windeployqt(config, *, commands):
    """解析 windeployqt 命令（Windows Qt 部署用）。

    查找顺序：``[qt] windeployqt`` > ``[qt] prefix/bin`` > ``qmake -query
    QT_INSTALL_BINS`` > PATH（PATH 候选按顺序交给公共探测函数
    :func:`cxx_tools.common.tools.resolve_tool`）。只在候选真实存在/
    可执行时返回；找不到时返回空字符串，由调用方给出可操作的错误信息。

    Args:
        config (Config): 项目配置。
        commands (CommandPort): 执行 ``qmake -query`` 的命令端口。

    Returns:
        str: 可用的 windeployqt 路径；找不到时返回空字符串。
    """
    names = ("windeployqt.exe", "windeployqt6.exe", "windeployqt")
    explicit = config.get("qt", "windeployqt")
    if explicit:
        found = shutil.which(explicit)
        if found:
            return found
        return explicit if os.path.isfile(explicit) else ""
    prefix = config.path("qt", "prefix", "")
    if prefix:
        candidate = _first_file(os.path.join(prefix, "bin"), names)
        if candidate:
            return candidate
    qmake = find_qmake(config)
    if qmake and shutil.which(qmake):
        code, output = commands.run(
            [qmake, "-query", "QT_INSTALL_BINS"], check=False)
        if code == 0 and output.strip():
            bindir = output.strip().splitlines()[0].strip()
            candidate = _first_file(bindir, names)
            if candidate:
                return candidate
    return resolve_tool(names) or ""


def _first_file(directory, names):
    """返回目录中第一个存在的候选文件名。

    Args:
        directory (str): 目录路径。
        names (tuple[str, ...]): 候选文件名。

    Returns:
        str: 找到的文件路径；都没有时返回空字符串。
    """
    if not directory:
        return ""
    for name in names:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            return candidate
    return ""


def cmake_define_argument(arguments, name):
    """返回 argv 里设置 ``name`` 的 CMake 定义参数；未设置时返回空串。

    CMake 接受 ``-D<name>=<value>`` 与 ``-D <name>=<value>`` 两种写法。
    返回原样匹配到的那个 argv 元素（分体写法返回 ``<name>=<value>``，连写
    写法返回 ``-D<name>=<value>``），调用方既能判空，也能原样显示。

    ``[build] cmake_args`` 的安装前缀检查与构建器的 ``CMAKE_PREFIX_PATH``
    检查问的是同一个问题，只在一处解析，避免两套写法判断不一致。

    Args:
        arguments (list[str]): 已拆分的 CMake 参数。
        name (str): 定义名，例如 ``CMAKE_INSTALL_PREFIX``。

    Returns:
        str: 匹配到的参数；未设置时返回空字符串。
    """
    prefix = name + "="
    for index, item in enumerate(arguments):
        if item.startswith("-D" + prefix):
            return item
        if (item == "-D" and index + 1 < len(arguments)
                and arguments[index + 1].startswith(prefix)):
            return arguments[index + 1]
    return ""


def cmake_install_prefix_override(config):
    """返回 ``[build] cmake_args`` 里显式设置的 ``CMAKE_INSTALL_PREFIX`` 参数。

    Windows 包是自包含 staging：安装前缀由工具决定（默认 ``/``）、再靠
    DESTDIR 收进 staging；用户覆盖前缀只会把包内布局改成嵌套目录、意图被
    静默改写。需要改前缀时用 ``[build] install_prefix``；预检用本函数提前
    拒绝 cmake_args 里的覆盖，运行期不重复判定，保证两边结论一致。

    Args:
        config (Config): 项目配置。

    Returns:
        str: 形如 ``-DCMAKE_INSTALL_PREFIX=...`` 的参数；未设置时返回空字符串。
    """
    return cmake_define_argument(
        split_args(config.get("build", "cmake_args")),
        "CMAKE_INSTALL_PREFIX")


# ``[build] install`` 的合法取值。``auto`` 在构建后探测构建系统是否真的
# 生成 install 目标：没有时直接收构建产物，避免白跑一次注定失败的安装，
# 也避免第三方子工程的 install 规则把开发文件塞进包。
INSTALL_MODES = ("auto", "true", "false")


def install_mode(config):
    """返回 ``[build] install`` 归一化后的值。

    配置加载期已严格校验：``[build] install`` 只接受 TOML 布尔或字符串
    ``"auto"``，这里把布尔归一化为 ``true``/``false``。缺省值为 ``auto``。

    Args:
        config (Config): 项目配置。

    Returns:
        str: ``auto``、``true`` 或 ``false``。

    Raises:
        ConfigError: 取值不在 :data:`INSTALL_MODES` 内。
    """
    value = config.get_choice("build", "install")
    if value not in INSTALL_MODES:
        raise ConfigError(
            "unsupported [build] install: %s; choose %s"
            % (value, ", ".join(INSTALL_MODES)))
    return value


def configured_install_prefix(config):
    """返回显式配置的 ``[build] install_prefix``。

    Args:
        config (Config): 项目配置。

    Returns:
        str: 配置值；未配置或显式空值时返回空字符串。
    """
    return config.get("build", "install_prefix")


def resolve_install_prefix(config, install_dir=""):
    """返回本次运行使用的安装前缀。

    优先级：显式 ``[build] install_prefix`` > 平台默认。Windows 默认 ``/``
    （DESTDIR 把绝对安装目的地收进 staging）；POSIX 回退 ``install_dir``，
    两者都没有时返回空字符串，表示使用 CMake 的默认安装前缀。

    Args:
        config (Config): 项目配置。
        install_dir (str): POSIX 上的目标机安装目录。

    Returns:
        str: 安装前缀；空字符串表示使用 CMake 默认前缀。
    """
    explicit = configured_install_prefix(config)
    if explicit:
        return explicit
    if host.is_windows():
        return "/"
    return install_dir or ""


def validate_install_prefix(config):
    """校验显式配置的安装前缀，不修改文件系统。

    前缀是目标机上的绝对安装路径：必须绝对、已规范化、不含 ``..``；末尾斜杠
    按规范化接受，``/`` 单独放行（自包含 staging 的根前缀）。

    Args:
        config (Config): 项目配置。

    Raises:
        ConfigError: 前缀不是绝对路径、含 ``..``，或（除末尾斜杠外）未规范化。
    """
    value = configured_install_prefix(config)
    if not value or value == "/":
        return
    if not is_absolute_path(value):
        raise ConfigError(
            "[build] install_prefix must be absolute: %s" % value)
    if ".." in value.replace("\\", "/").split("/"):
        raise ConfigError(
            "[build] install_prefix must not contain '..': %s" % value)
    normalized = os.path.normpath(value).replace("\\", "/").rstrip("/")
    if normalized != value.replace("\\", "/").rstrip("/"):
        raise ConfigError(
            "[build] install_prefix must be normalized: %s" % value)


def readelf_command(config):
    """返回本次运行使用的 readelf 命令。

    ``[cross] readelf`` 是目标 readelf，只在交叉模式下生效；native 模式使用
    PATH 中的 readelf。依赖解析、架构识别、GLIBC 审计与预检共用这一份判定，
    交叉段的工具配置不会意外作用到 native 运行。

    Args:
        config (Config): 项目配置。

    Returns:
        str: readelf 命令名或路径。
    """
    if config.get_bool("cross", "enabled"):
        return config.get("cross", "readelf") or "readelf"
    return "readelf"


def qmake_project_file(config, source):
    """解析 qmake 入口 ``.pro`` 文件。

    构建与预检共用这一份查找/报错规则；两边各自实现时，预检可能放行一个
    构建阶段必然失败的配置。

    Args:
        config (Config): 项目配置。
        source (str): 源码目录。

    Returns:
        str: ``.pro`` 文件绝对路径。

    Raises:
        ConfigError: 配置的文件不存在，或自动查找失败/有歧义。
    """
    configured = config.get("build", "project_file")
    if configured:
        project = resolve(config.root, configured)
        if not os.path.isfile(project):
            raise ConfigError("qmake project_file not found: %s" % project)
        return project
    projects = pro_files(source)
    if not projects:
        raise ConfigError("no .pro file in %s" % source)
    if len(projects) > 1:
        names = ", ".join(os.path.basename(item) for item in projects)
        raise ConfigError(
            "multiple .pro files found in %s: %s; "
            "set [build] project_file" % (source, names))
    return projects[0]


def configured_arch(config) -> str | None:
    """返回显式配置的架构覆盖值。

    优先级：``[package] arch`` > ``[cross] arch``；取值为空或 ``auto`` 时返回
    None，表示按可执行文件的实际架构探测。``[cross] arch`` 只在
    ``cross.enabled = true`` 时生效；Windows 上启用交叉编译本身是配置错误。
    ``detect_arch()`` 与 ``plan()`` 共用这一份优先级规则，避免计划里报告的
    架构与真实产物不一致。

    Args:
        config (Config): 项目配置。

    Returns:
        str | None: 显式架构名；未配置或为 ``auto`` 时返回 None。
    """
    override = config.get("package", "arch")
    if override and override != "auto":
        return override
    if config.get_bool("cross", "enabled"):
        return config.get("cross", "arch") or None
    return None


# 显式架构接受的输入名：canonical 名（三元组第 0 位，如 x86_64/armv7l/i686）
# 与 deb 名（第 1 位，如 amd64/armhf/i386）。rpm 名（第 2 位）只用于输出，
# 不作为输入。三元组本身来自 deps.elf.ARCH_TRIPLES，不在两边各写一份。
_EXPLICIT_ARCH_ALIASES = {
    alias: triple
    for triple in ARCH_TRIPLES.values()
    for alias in triple[:2]
}

# macOS 的包名用 Mach-O 架构名（``macho._CPU_ARCH`` 的命名）。Linux 三元组名在
# macOS 上没有意义：显式 ``arch="arm64"`` 与显式 ``arch="aarch64"`` 都应得到
# ``arm64``，与自动探测一致；若沿用 Linux 三元组，包名会变成 ``aarch64``，
# 同一台机器上"显式 arch / 自动探测 / --dry-run"三者不一致。
_MACOS_ARCH_ALIASES = {
    "aarch64": "arm64",
    "arm64": "arm64",
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "i686": "i386",
    "i386": "i386",
    "armv7l": "arm",
    "armhf": "arm",
    "arm": "arm",
}


def _explicit_arch_tuple(value):
    """把显式架构别名展开为 tar/deb/rpm 三套名称。

    ``[package].arch`` 是人类写的单值；deb 的 ``x86_64`` 必须落成
    ``amd64``，rpm 的 ``armhf`` 必须落成 ``armv7hl``。macOS 上使用 Mach-O
    架构名（``arm64``/``x86_64``/``i386``/``arm``），Linux 三元组名按 Mach-O
    名称归一，从而与自动探测出的包名一致。未知值原样保留，由用户对目标格式
    负责。

    Args:
        value (str): 显式架构。

    Returns:
        tuple[str, str, str]: 三套格式的架构名。
    """
    lowered = value.lower()
    if host.is_macos():
        name = _MACOS_ARCH_ALIASES.get(lowered)
        if name is not None:
            return (name, name, name)
        return (value, value, value)
    return _EXPLICIT_ARCH_ALIASES.get(lowered, (value, value, value))


def planned_arch(config):
    """返回 ``--dry-run`` 计划使用的架构三元组。

    计划必须打印真实产物名：显式架构走与 :func:`detect_arch` 相同的
    :func:`_explicit_arch_tuple` 归一化（Linux 上 ``arm64`` → tar 的
    ``aarch64``、``x86_64`` → deb 的 ``amd64``；macOS 上统一为 Mach-O 架构名
    ``arm64``/``x86_64``）。没有显式配置时打包阶段要按实际产物探测，计划阶段
    无法预知，用占位符标出三个槽位。

    Args:
        config (Config): 项目配置。

    Returns:
        tuple[str, str, str]: 依次为 tar、deb、rpm 架构名。
    """
    explicit = configured_arch(config)
    if explicit:
        return _explicit_arch_tuple(explicit)
    placeholder = "<target-arch>"
    return (placeholder, placeholder, placeholder)


def detect_arch(config, app_path, *, commands):
    """确定 tar、deb、rpm、zip 使用的架构标识。

    Windows 上按 PE 头的 Machine 字段得出 ``win64``/``win32`` 等；Linux 上按
    ELF 机器类型映射为各包格式使用的架构名；macOS 上按 Mach-O CPU type，同时
    含 ``x86_64``/``arm64`` 的 fat 二进制记为 ``universal2``。

    Args:
        config (Config): 项目配置。
        app_path (str): 已安装的可执行文件路径。
        commands (CommandPort): 执行 readelf 的命令端口（Linux）。

    Returns:
        tuple[str, str, str]: 依次为 tar、deb、rpm 架构名。

    Raises:
        ConfigError: 未配置显式架构且缺少 readelf。
        PackError: 无法从 ELF/PE/Mach-O 探测架构，且没有配置显式覆盖。
    """
    explicit = configured_arch(config)
    if explicit:
        return _explicit_arch_tuple(explicit)
    if host.is_windows():
        name = pe_machine_arch(app_path)
        if name == "unknown":
            raise PackError(
                "cannot determine target architecture; set [package] arch")
        return (name, name, name)
    if host.is_macos():
        architectures = macho_architectures(app_path)
        if {"x86_64", "arm64"} <= set(architectures):
            name = "universal2"
        else:
            name = macho_arch(app_path)
        if not name or name == "unknown":
            raise PackError(
                "cannot determine target architecture; set [package] arch")
        return (name, name, name)
    readelf = readelf_command(config)
    if not shutil.which(readelf):
        # 静态产物若未配置显式架构，预检仍要求 readelf；这里给出可操作
        # 的结论，而不是让子进程抛 FileNotFoundError 变成"文件系统错误"。
        raise ConfigError(
            "readelf not found: %s; required to determine target architecture "
            "(set [package] arch to skip architecture detection)" % readelf)
    arch = machine_arch(app_path, readelf, commands=commands)
    if "unknown" in arch:
        raise PackError(
            "cannot determine target architecture; set [package] arch")
    return arch
