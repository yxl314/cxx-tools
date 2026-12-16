# -*- coding: utf-8 -*-
"""依赖收集入口与 ELF 运行时依赖收集的内部实现，不属于公开 API。

宿主平台决定使用哪个收集器：Linux 走 ELF 的 readelf/ldd 闭包，Windows
走 PE 导入表闭包（:mod:`cxx_tools.pkg.deps.windows`），macOS 走 Mach-O 的
install_name_tool 闭包（:mod:`cxx_tools.pkg.deps.macos`）。
"""

import os
import shutil

from ...common import host
from ...common.log import log
from ..layout import config_lib_dirs, readelf_command, unique_dirs
from .elf import has_dynamic_section, ldd_map, read_needed
from ...common.paths import ensure_dir
from ...common.errors import ConfigError
from ...common.preflight import require_tool
from ..errors import PackError
from .windows import WindowsDependencyCollector
from .macos import MachODependencyCollector


_SYSTEM_PREFIXES = (
    "libc.so", "libm.so", "libpthread.so", "libdl.so", "librt.so",
    "ld-linux", "linux-vdso", "libresolv.so", "libnsl.so",
    "libutil.so", "libcrypt.so",
)

# 解析 sysroot 内符号链接时的最大跳数：防止畸形/恶意链接环把打包挂住。
_MAX_SYMLINK_HOPS = 64


def _is_shared_library_name(name):
    """判断文件名是否像 ELF 共享库。

    Args:
        name (str): 文件名。

    Returns:
        bool: 形如 ``libfoo.so`` / ``libfoo.so.1`` 时返回 True。
    """
    return ".so" in name


def is_system_library(name):
    """判断依赖是否属于不应打包的系统库。

    Args:
        name (str): 库文件名或路径。

    Returns:
        bool: 属于系统库时返回 True。
    """
    base = os.path.basename(name)
    return any(base.startswith(prefix) for prefix in _SYSTEM_PREFIXES)


class DependencyCollector(object):
    """收集 native 或 cross ELF 对象的 DT_NEEDED 依赖闭包。

    native 模式以 ``readelf`` 的 NEEDED 列表为准，``ldd`` 只用于建立
    soname 到宿主路径的映射，避免宿主预加载库被误打包。

    Args:
        config (Config): 项目配置。
        lib_dir (str): 暂存目录中的 lib 目录。
        app_path (str): 待分析的可执行文件路径。
        commands (CommandPort): 执行 readelf/ldd 的命令端口。
    """

    def __init__(self, config, lib_dir, app_path="", *, commands):
        """初始化依赖收集器。

        Args:
            config (Config): 项目配置。
            lib_dir (str): 暂存目录中的 lib 目录。
            app_path (str): 待分析的可执行文件路径。
            commands (CommandPort): 执行 readelf/ldd 的命令端口。
        """
        self.config = config
        self.lib_dir = lib_dir
        self.app_path = app_path
        self._commands = commands
        self.needed = set()
        self.readelf = readelf_command(config)
        self.cross = config.get_bool("cross", "enabled")
        # 主程序所在目录也是依赖搜索目录：有的安装规则把共享库放在
        # bin/ 旁边（$ORIGIN 解析的库在 staging 里尚未被 ldd 找到时更明显）。
        self.app_dir = os.path.dirname(app_path) if app_path else ""
        # 交叉模式的 sysroot：构建机根目录与目标机根目录不同，sysroot 内的
        # 绝对符号链接必须按 sysroot 根解析，不能回落到宿主机文件。
        self.sysroot = (config.path("cross", "sysroot", "")
                        if self.cross else "")
        # 构建目录推导要遍历整棵构建树，代价与依赖数量无关而只与树大小有关：
        # 收集一个闭包内的多个依赖时不能每个对象都重扫一遍。
        self._build_lib_dirs_cache = None
        self._native_library_paths_cache = None

    def collect(self):
        """收集目标可执行文件的全部依赖。

        Returns:
            set[str]: 已收集的依赖 soname 集合。

        Raises:
            ConfigError: 依赖解析所需的外部工具不可用。
            PackError: 未设置可执行文件路径，或依赖无法解析。
        """
        if not self.app_path:
            raise PackError("dependency collection requires an executable")
        if not has_dynamic_section(self.app_path):
            # 静态链接的可执行文件没有 DT_NEEDED：不需要 readelf/ldd，也不
            # 应有动态依赖；工具缺失不应让静态产物打包失败。
            log("collect dependencies: static executable, skipped")
            return self.needed
        self._require_tools()
        if self.cross:
            log("collect dependencies: cross/readelf")
            self._collect_cross(self.app_path)
        else:
            log("collect dependencies: native/readelf")
            self._collect_native(self.app_path)
        return self.needed

    def collect_path(self, path):
        """收集额外一个 ELF 对象的依赖闭包。

        Args:
            path (str): 待分析的 ELF 文件路径。

        Returns:
            set[str]: 已收集的依赖 soname 集合。

        Raises:
            ConfigError: 依赖解析所需的外部工具不可用。
            PackError: 依赖无法解析。
        """
        if not has_dynamic_section(path):
            log("collect dependencies: static object skipped: %s" % path)
            return self.needed
        self._require_tools()
        if self.cross:
            self._collect_cross(path)
        else:
            self._collect_native(path)
        return self.needed

    def _require_tools(self):
        """确认依赖解析所需的外部工具可用。

        readelf（native/cross）与 ldd（仅 native）都由本类通过子进程调用；
        缺工具属于环境/路径错误，必须在调用前按公开异常契约报出来，不能等到
        子进程启动失败才变成"打包失败"。

        Raises:
            ConfigError: readelf 或 ldd 不可用。
        """
        require_tool(self.readelf, "readelf", ConfigError)
        if not self.cross:
            require_tool("ldd", "ldd", ConfigError)

    def _native_library_paths(self):
        """返回 native 依赖解析使用的库搜索目录。

        staging 里已安装的库（``lib_dir``）、主程序所在目录与构建目录都要
        参与搜索：项目自身的共享库可能已被安装规则放进 staging，或留在
        CMake 的构建子目录里，而不是 ``build/lib``。

        结果缓存：闭包内每分析一个 ELF 都要构造一次 ``ldd`` 环境，但整棵树
        只需扫描一次。

        Returns:
            list[str]: 去重后的库搜索目录列表。
        """
        if self._native_library_paths_cache is not None:
            return list(self._native_library_paths_cache)
        dirs = [self.lib_dir, self.app_dir]
        dirs.extend(self._build_lib_dirs())
        dirs.extend(config_lib_dirs(self.config, "build"))
        dirs.extend(config_lib_dirs(self.config, "package"))
        dirs.extend(self._qt_library_paths())
        self._native_library_paths_cache = unique_dirs(dirs)
        return list(self._native_library_paths_cache)

    def _qt_library_paths(self):
        """返回 Qt 安装目录下的库搜索目录。

        Returns:
            list[str]: ``lib`` 与 ``lib64`` 目录；未配置 prefix 时为空列表。
        """
        prefix = self.config.path("qt", "prefix", "")
        if not prefix:
            return []
        return [os.path.join(prefix, "lib"), os.path.join(prefix, "lib64")]

    def _build_lib_dirs(self):
        """返回构建目录及其下存放共享库的子目录。

        构建产物不一定在 ``build/lib``：CMake 的 ``add_subdirectory`` 会把
        共享库放在 ``build/<sub>/``。这里只收集真正含共享库的子目录，避免把
        整棵构建树都塞进 ``LD_LIBRARY_PATH``。

        Returns:
            list[str]: 目录列表。
        """
        if self._build_lib_dirs_cache is not None:
            return list(self._build_lib_dirs_cache)
        dirs = []
        build_dir = self.config.path("build", "build_dir", "build")
        if not build_dir or not os.path.isdir(build_dir):
            self._build_lib_dirs_cache = dirs
            return list(dirs)
        dirs.append(build_dir)
        for base, _dirs, _files in os.walk(build_dir):
            if base == build_dir:
                continue
            if any(_is_shared_library_name(name) for name in _files):
                dirs.append(base)
        self._build_lib_dirs_cache = dirs
        return list(dirs)

    def _native_environment(self, current):
        """构造 native ldd 的受控环境变量。

        除固定的项目搜索目录外，把当前分析对象所在目录放在最前面：闭包中
        的库可能只在它自己的目录里找得到兄弟依赖（暂无 RPATH 或 staging 中
        的额外 ELF），这是 ``$ORIGIN`` 语义的兜底。

        Args:
            current (str): 当前分析的 ELF 文件路径。

        Returns:
            dict: 传给子进程的环境变量覆盖。
        """
        paths = self._native_library_paths()
        current_dir = os.path.dirname(os.path.abspath(current))
        if current_dir:
            paths = [current_dir] + [item for item in paths
                                     if item != current_dir]
        return {
            "LD_PRELOAD": "",
            "LD_LIBRARY_PATH": os.pathsep.join(paths),
            "LC_ALL": "C",
            "LANG": "C",
        }

    def _collect_native(self, start):
        """以 readelf/ldd 收集 native 依赖并复制到 lib 目录。

        ldd 只用于建立 soname 到宿主路径的映射；LD_LIBRARY_PATH 限定在项目
        构建产物、staging 与配置的库目录，避免把宿主预加载库误打包。

        Args:
            start (str): 起始 ELF 文件路径。

        Returns:
            None: 依赖已复制到 ``lib_dir``；结果写入 ``self.needed``。

        Raises:
            PackError: 依赖无法解析或复制失败。
        """
        cache = {}

        def resolve(name, current):
            """把 soname 解析为宿主上的实际路径。

            Args:
                name (str): 依赖的 soname。
                current (str): 当前分析的 ELF 文件路径。

            Returns:
                str: 解析到的库路径；解析不到时返回空字符串。
            """
            if current not in cache:
                mapping, _missing = ldd_map(
                    current, env=self._native_environment(current),
                    commands=self._commands)
                cache[current] = mapping
            return cache[current].get(name, "")

        self._collect_closure(start, resolve)

    def _cross_library_paths(self):
        """返回 cross 依赖解析使用的 sysroot 和目标库目录。

        native 与 cross 对 ``[package].lib_dirs`` 的语义应一致：目标库只放在
        package 段配置的目录里时，交叉打包同样要能找到。

        sysroot 的真实布局有两大类：

        - Debian/Ubuntu multiarch：``<sysroot>/usr/lib/<triple>/``（以及
          ``lib/<triple>``、``usr/lib64/<triple>``）；
        - 顶层 triple 目录：``<sysroot>/<triple>/lib`` / ``<sysroot>/<triple>/
          usr/lib``。

        只扫 ``<sysroot>/{lib,usr/lib}`` 顶层，或把 triple 拼成
        ``<sysroot>/lib/<triple>`` 都会漏掉真实 sysroot 里的目标库（库明明
        存在却报 unresolved dependency）。这里把 multiarch 子目录与顶层
        triple 目录都展开。

        Returns:
            list[str]: 去重后的目标库目录列表。
        """
        dirs = [self.lib_dir] + self._build_lib_dirs()
        sysroot = self.sysroot
        if sysroot and os.path.isdir(sysroot):
            dirs.extend(_sysroot_library_dirs(sysroot))
        dirs.extend(config_lib_dirs(self.config, "cross"))
        dirs.extend(config_lib_dirs(self.config, "package"))
        dirs.extend(self._qt_library_paths())
        return unique_dirs(dirs)

    def _resolve_cross(self, name, current=""):
        """在 sysroot 和目标库目录中解析一个 soname。

        Args:
            name (str): 依赖的 soname。
            current (str): 当前分析的 ELF 文件路径；其所在目录优先搜索。

        Returns:
            str: 解析到的路径；不存在时返回空字符串。
        """
        dirs = self._cross_library_paths()
        current_dir = (os.path.dirname(os.path.abspath(current))
                       if current else "")
        if current_dir:
            dirs = [current_dir] + [item for item in dirs
                                    if item != current_dir]
        for folder in dirs:
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate) or os.path.islink(candidate):
                return candidate
        return ""

    def _collect_cross(self, start):
        """以 target-readelf 和 sysroot 收集交叉依赖。

        Args:
            start (str): 起始 ELF 文件路径。

        Raises:
            PackError: 交叉依赖无法解析或复制失败。
        """
        self._collect_closure(start, self._resolve_cross)

    def _collect_closure(self, start, resolve):
        """按 DT_NEEDED 遍历依赖闭包，把库复制进 lib 目录。

        native 与 cross 的差别只在"soname 怎么解析成路径"；闭包遍历、去重、
        复制和入队只有这一份实现。

        Args:
            start (str): 起始 ELF 文件路径。
            resolve (callable): ``(soname, 当前文件) -> 库路径``，解析不到时
                返回空字符串。

        Raises:
            PackError: 依赖无法解析或复制失败。
        """
        queue = [start]
        seen = set()
        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            for name in read_needed(current, self.readelf,
                                    commands=self._commands):
                _validate_dependency_name(name, current)
                if is_system_library(name):
                    continue
                source = resolve(name, current)
                if not source:
                    raise PackError(
                        "unresolved dependency %s of %s" % (name, current))
                self._bundle(name, source, queue)

    def _bundle(self, name, source, queue):
        """把一个依赖复制到 lib 目录，并把副本加入待分析队列。

        Args:
            name (str): 依赖 soname。
            source (str): 解析到的库路径。
            queue (list[str]): 待分析的 ELF 队列。
        """
        destination = os.path.join(self.lib_dir, name)
        if name not in self.needed:
            # 库已经在 lib 目录里时不能对自己 copy2，否则抛 SameFileError。
            if os.path.abspath(source) != os.path.abspath(destination):
                self._copy_real_file(source, destination)
            log("bundle %s" % name)
            self.needed.add(name)
        queue.append(destination)

    def _copy_real_file(self, source, destination):
        """复制 soname 符号链接指向的真实文件。

        Args:
            source (str): 源库路径，可能是符号链接。
            destination (str): 暂存目录中的目标路径。

        Raises:
            PackError: 源文件无法解析为常规文件；cross 模式下 sysroot 内的
                绝对符号链接不能回落到宿主机文件。
        """
        ensure_dir(os.path.dirname(destination))
        real = self._real_dependency_file(source)
        if not os.path.isfile(real):
            # 只有 sysroot 内的绝对链接才按"目标机根目录解析失败"报错；
            # staging/build/lib_dirs 里的坏链接仍是普通的非常规文件问题，
            # 不能冠以 inside cross sysroot 误导排查。
            if (self.sysroot and os.path.islink(source)
                    and _inside_sysroot(source, self.sysroot)):
                raise PackError(
                    "cannot resolve dependency symlink inside cross sysroot "
                    "%s: %s -> %s" % (
                        self.sysroot, source, os.readlink(source)))
            raise PackError("dependency is not a regular file: %s" % source)
        shutil.copy2(real, destination)

    def _real_dependency_file(self, source):
        """把依赖源路径解析为可复制的真实文件路径。

        native 模式按宿主根解析（原行为）；cross 且配置了 sysroot 时，
        sysroot 内的路径按 sysroot 语义解析——绝对符号链接的目标是目标机的
        根目录，不能按构建机根解析（否则会把宿主机上的同名库静默打进包）。

        Args:
            source (str): 依赖源路径，可能是符号链接。

        Returns:
            str: 真实文件路径。
        """
        if self.sysroot:
            resolved = _resolve_inside_sysroot(source, self.sysroot)
            if resolved is not None:
                return resolved
        return os.path.realpath(source)


def _is_multiarch_dir_name(name):
    """判断目录名是否像目标架构的 multiarch triple 目录。

    Debian/Ubuntu 的库目录是 ``x86_64-linux-gnu``、``aarch64-linux-gnu``、
    ``arm-linux-gnueabihf``、``x86_64-linux-musl`` 等形式；共同点是名字里带
    ``-linux-``。用它做过滤，不依赖 ``[cross].arch`` 的拼写（arch 别名与
    triple 不是一一对应）。

    Args:
        name (str): 目录名。

    Returns:
        bool: 像 multiarch 目录时返回 True。
    """
    return "-linux-" in name


def _sysroot_library_dirs(sysroot):
    """展开 sysroot 里的目标库搜索目录。

    覆盖常见的两类 sysroot 布局：

    - 扁平：``<sysroot>/lib``、``<sysroot>/lib64``、``<sysroot>/usr/lib``、
      ``<sysroot>/usr/lib64``；
    - multiarch：上述目录下按 triple 命名的子目录
      （``<sysroot>/usr/lib/x86_64-linux-gnu`` 等）；
    - 顶层 triple 目录：``<sysroot>/<triple>/lib``、
      ``<sysroot>/<triple>/lib64``、``<sysroot>/<triple>/usr/lib``、
      ``<sysroot>/<triple>/usr/lib64``。

    Args:
        sysroot (str): sysroot 根目录（调用方已确认存在）。

    Returns:
        list[str]: 目录列表（未去重、未过滤存在性；调用方统一用
            :func:`unique_dirs` 处理）。
    """
    dirs = []
    lib_parents = ("lib", "lib64", "usr/lib", "usr/lib64")
    for relative in lib_parents:
        parent = os.path.join(sysroot, *relative.split("/"))
        if not os.path.isdir(parent):
            continue
        dirs.append(parent)
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            names = []
        for name in names:
            child = os.path.join(parent, name)
            if os.path.isdir(child) and _is_multiarch_dir_name(name):
                dirs.append(child)
    try:
        names = sorted(os.listdir(sysroot))
    except OSError:
        names = []
    for name in names:
        if not _is_multiarch_dir_name(name):
            continue
        triple = os.path.join(sysroot, name)
        if not os.path.isdir(triple):
            continue
        for relative in lib_parents:
            dirs.append(os.path.join(triple, *relative.split("/")))
    return dirs


def _inside_sysroot(path, sysroot):
    """判断路径字符串是否位于 sysroot 内（不做符号链接解析）。

    Args:
        path (str): 待判断路径。
        sysroot (str): sysroot 根目录。

    Returns:
        bool: 路径等于 sysroot 根或位于其下时返回 True。
    """
    root = os.path.abspath(sysroot)
    candidate = os.path.abspath(path)
    return candidate == root or candidate.startswith(root + os.sep)


def _resolve_inside_sysroot(source, sysroot):
    """按 sysroot 语义解析路径中的符号链接。

    sysroot 里常见以目标机绝对路径为目标的符号链接（如
    ``usr/lib/libfoo.so.1 -> /usr/lib/libfoo.so.1.2.3``）。逐段解析路径组件：
    绝对链接从 sysroot 根重新开始，相对链接按链接所在目录解析；``..`` 最多
    退到 sysroot 根，因此结果按构造不会指到 sysroot 之外。

    Args:
        source (str): sysroot 内的路径。
        sysroot (str): sysroot 根目录。

    Returns:
        str | None: sysroot 内的解析结果；``source`` 不在 sysroot 内时返回
            None。

    Raises:
        PackError: 符号链接层数超过 ``_MAX_SYMLINK_HOPS``（疑似链接环）。
    """
    if not _inside_sysroot(source, sysroot):
        return None
    root = os.path.abspath(sysroot)
    path = os.path.abspath(source)
    relative = os.path.relpath(path, root)
    stack = []
    pending = [] if relative == "." else relative.split(os.sep)
    pending.reverse()
    hops = 0
    while pending:
        part = pending.pop()
        if part in ("", "."):
            continue
        if part == "..":
            if stack:
                stack.pop()
            continue
        stack.append(part)
        candidate = os.path.join(root, *stack)
        if not os.path.islink(candidate):
            continue
        hops += 1
        if hops > _MAX_SYMLINK_HOPS:
            raise PackError(
                "too many levels of symbolic links in cross sysroot: %s"
                % source)
        target = os.readlink(candidate)
        stack.pop()
        if os.path.isabs(target):
            # 绝对链接的目标是目标机根目录：从 sysroot 根重新开始。
            stack = []
            parts = [item for item in target.split(os.sep)
                     if item not in ("", ".")]
        else:
            parts = target.split(os.sep)
        pending.extend(reversed(parts))
    return os.path.join(root, *stack) if stack else root


def _validate_dependency_name(name, owner):
    """校验 DT_NEEDED 里的 soname 是纯文件名。

    soname 会被直接 ``os.path.join(lib_dir, name)`` 作为复制目标：带路径
    分隔符的条目（``../../etc/x``）会把文件写到 lib 目录之外甚至逃出
    staging，``..`` 还会让队列里出现目录。正常 soname 是纯文件名，带路径的
    DT_NEEDED 属于畸形/不受支持输入，按明确错误报出而不是静默改名。

    Args:
        name (str): DT_NEEDED 中的 soname。
        owner (str): 引用该依赖的文件路径，用于错误信息。

    Raises:
        PackError: soname 为空、含路径分隔符/NUL，或含 ``.``/``..`` 段。
    """
    if (not name or name in (".", "..") or "\x00" in name
            or "/" in name or "\\" in name):
        raise PackError(
            "malformed dependency name in %s: DT_NEEDED must be a file name "
            "without path separators: %r" % (owner, name))


def make_collector(config, stager, *, commands, lib_dir=None):
    """按宿主平台创建依赖收集器。

    Args:
        config (Config): 项目配置。
        stager (Stager): 已完成可执行文件定位的暂存管理器。
        commands (CommandPort): 执行 readelf/ldd 的命令端口；Windows 的 PE
            依赖闭包是纯 Python 解析，不需要它。
        lib_dir (str | None): macOS 依赖目录；None 使用 stager.lib_dir。

    Returns:
        object: 具备 ``collect()`` 与 ``needed`` 的依赖收集器；Linux 返回
            :class:`DependencyCollector`，Windows 返回
            :class:`WindowsDependencyCollector`，macOS 返回
            :class:`MachODependencyCollector`。
    """
    if host.is_windows():
        return WindowsDependencyCollector(
            config, stager.root, stager.app_path)
    if host.is_macos():
        return MachODependencyCollector(
            config, lib_dir or stager.lib_dir, stager.app_path,
            commands=commands)
    return DependencyCollector(config, stager.lib_dir, stager.app_path,
                               commands=commands)
