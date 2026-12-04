# -*- coding: utf-8 -*-
"""依赖收集入口与 ELF 运行时依赖收集的内部实现，不属于公开 API。

宿主平台决定使用哪个收集器：POSIX 走 ELF 的 readelf/ldd 闭包，Windows
走 PE 导入表闭包（:mod:`cxx_tools.pkg.deps.windows`）。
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

        Returns:
            list[str]: 去重后的库搜索目录列表。
        """
        dirs = self._build_lib_dirs()
        dirs.extend(config_lib_dirs(self.config, "build"))
        dirs.extend(config_lib_dirs(self.config, "package"))
        dirs.extend(self._qt_library_paths())
        return unique_dirs(dirs)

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
        """返回构建目录及其下的 lib/lib64 子目录。

        搜索构建期依赖和打包期依赖都要看同一批目录；两处各写一遍时，谁漏了
        lib64 谁就少收一个库。

        Returns:
            list[str]: 目录列表。
        """
        dirs = []
        build_dir = self.config.path("build", "build_dir", "build")
        if not build_dir or not os.path.isdir(build_dir):
            return dirs
        dirs.append(build_dir)
        for base, _dirs, _files in os.walk(build_dir):
            if os.path.basename(base) in ("lib", "lib64"):
                dirs.append(base)
        return dirs

    def _collect_native(self, start):
        """以 readelf/ldd 收集 native 依赖并复制到 lib 目录。

        ldd 只用于建立 soname 到宿主路径的映射；LD_LIBRARY_PATH 限定在项目
        构建产物和配置的库目录，避免把宿主预加载库误打包。

        Args:
            start (str): 起始 ELF 文件路径。

        Returns:
            None: 依赖已复制到 ``lib_dir``；结果写入 ``self.needed``。

        Raises:
            PackError: 依赖无法解析或复制失败。
        """
        environment = {
            "LD_PRELOAD": "",
            "LD_LIBRARY_PATH": os.pathsep.join(self._native_library_paths()),
            "LC_ALL": "C",
            "LANG": "C",
        }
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
                cache[current] = ldd_map(
                    current, env=environment, commands=self._commands)
            return cache[current].get(name, "")

        self._collect_closure(start, resolve)

    def _cross_library_paths(self):
        """返回 cross 依赖解析使用的 sysroot 和目标库目录。

        Returns:
            list[str]: 去重后的目标库目录列表。
        """
        dirs = [self.lib_dir] + self._build_lib_dirs()
        sysroot = self.config.path("cross", "sysroot", "")
        if sysroot and os.path.isdir(sysroot):
            dirs.extend([
                os.path.join(sysroot, "lib"),
                os.path.join(sysroot, "usr", "lib"),
            ])
            for name in os.listdir(sysroot):
                if name.endswith("-linux-gnu") or name.endswith("-linux-gnueabihf"):
                    dirs.append(os.path.join(sysroot, "lib", name))
                    dirs.append(os.path.join(sysroot, "usr", "lib", name))
        dirs.extend(config_lib_dirs(self.config, "cross"))
        dirs.extend(self._qt_library_paths())
        return unique_dirs(dirs)

    def _resolve_cross(self, name):
        """在 sysroot 和目标库目录中解析一个 soname。

        Args:
            name (str): 依赖的 soname。

        Returns:
            str: 解析到的路径；不存在时返回空字符串。
        """
        for folder in self._cross_library_paths():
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
        self._collect_closure(
            start, lambda name, _current: self._resolve_cross(name))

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

    @staticmethod
    def _copy_real_file(source, destination):
        """复制 soname 符号链接指向的真实文件。

        Args:
            source (str): 源库路径，可能是符号链接。
            destination (str): 暂存目录中的目标路径。

        Raises:
            PackError: 源文件不是常规文件。
        """
        ensure_dir(os.path.dirname(destination))
        real = os.path.realpath(source)
        if not os.path.isfile(real):
            raise PackError("dependency is not a regular file: %s" % source)
        shutil.copy2(real, destination)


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
        object: 具备 ``collect()`` 与 ``needed`` 的依赖收集器；POSIX 返回
            :class:`DependencyCollector`，Windows 返回
            :class:`WindowsDependencyCollector`。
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
