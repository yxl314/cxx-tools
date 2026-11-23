# -*- coding: utf-8 -*-
"""Windows PE 依赖收集的内部实现。

Windows 没有 ldd 这样的运行时依赖映射工具：MSYS2/MinGW 的 Qt 和第三方库
（libpng、freetype、ICU、FFmpeg 等）都是普通 DLL，只有导入表能说明真实依赖。
本模块用 :mod:`cxx_tools.pkg.deps.pe` 递归解析 staging 中所有 exe/dll 的导入闭包，
从显式搜索目录补齐缺失 DLL，并把缺失依赖汇总成 :class:`PackError`——避免
产出"在开发机上能跑、到用户机上 0xc0000135"的包。

补齐位置按 Windows 加载器的查找规则决定：

- 主程序与 Qt 插件（windeployqt 部署在子目录里的 DLL）由主进程加载，依赖
  解析从主程序所在目录（staging 根目录）开始，因此缺失 DLL 复制到包根目录；
- 子目录里的其它可执行文件是独立子进程（例如随包附带的引擎 exe），它按自己
  所在目录解析依赖，因此其缺失 DLL 复制到该 exe 旁边。

`[package] files/dirs` 引入的目录同样会被扫描：只要其中有 PE 文件，就按上述
规则补齐/校验依赖，而不是"原样复制后不闻不问"。
"""

import os

from ..errors import PackError
from ..layout import config_lib_dirs
from ..support.command import log
from ..support.fs import copy_file
from .pe import import_basename, is_pe, is_system_dll, read_imports


def search_directories(config):
    """返回 Windows 依赖解析使用的显式搜索目录。

    顺序即优先级：Qt 安装目录的 ``bin``、``[build] lib_dirs``、
    ``[package] lib_dirs``、构建目录。只返回存在的目录并去重；不搜索 PATH，
    保证打包结果与开发机的 shell 环境无关。

    Args:
        config (Config): 项目配置。

    Returns:
        list[str]: 去重后的搜索目录列表。
    """
    candidates = []
    prefix = config.path_value("qt", "prefix", "")
    if prefix:
        candidates.append(os.path.join(prefix, "bin"))
    candidates.extend(config_lib_dirs(config, "build"))
    candidates.extend(config_lib_dirs(config, "package"))
    build_dir = config.path_value("build", "build_dir", "build")
    if build_dir:
        candidates.append(build_dir)
    result = []
    for directory in candidates:
        if directory and os.path.isdir(directory) and directory not in result:
            result.append(directory)
    return result


class WindowsDependencyCollector(object):
    """收集 Windows staging 中 PE 文件的导入闭包并补齐缺失 DLL。

    系统 DLL（``api-ms-win-*``、``kernel32`` 等）跳过；缺失依赖全部解析完后
    一次性报错，方便一次看全。同名 DLL 视为"已随包提供"，不重复复制。

    Args:
        config (Config): 项目配置。
        destination (str): staging 根目录（扫描全部 PE 文件的起点）。
        app_path (str): 主程序路径，用于确定"主程序所在目录"；为空时
            主程序目录就是 staging 根目录。
    """

    def __init__(self, config, destination, app_path=""):
        """初始化 PE 依赖收集器。

        Args:
            config (Config): 项目配置。
            destination (str): staging 根目录（扫描全部 PE 文件的起点）。
            app_path (str): 主程序路径；Windows 的 CMake install 规则可能把
                可执行文件装到 ``bin/`` 子目录，此时主程序目录不是 staging
                根目录，插件依赖要补到主程序旁边而不是包根目录。
        """
        self.config = config
        self.destination = destination
        app_dir = os.path.dirname(app_path) if app_path else ""
        # app_dir 必须落在 staging 内，否则说明调用方给错了路径。
        if not app_dir or not (os.path.normcase(app_dir) + os.sep).startswith(
                os.path.normcase(destination) + os.sep):
            app_dir = destination
        self.app_dir = app_dir
        self.search_dirs = search_directories(config)
        self.needed = set()
        self.copied = []
        self._provided = {}

    def collect(self):
        """补齐 staging 中全部 PE 文件的非系统 DLL 依赖。

        Returns:
            set[str]: 复制进 staging 的 DLL 文件名集合。

        Raises:
            PackError: 有非系统依赖无法从搜索目录解析（附带引用者列表）。
        """
        pe_files = self._pe_files()
        if not pe_files:
            raise PackError(
                "no PE executable found in staging: %s" % self.destination)
        runtime_dirs = self._runtime_directories(pe_files)
        queue = [(path, self._base_dir(path, runtime_dirs))
                 for path in pe_files]
        missing = []
        while queue:
            current, base_dir = queue.pop(0)
            for name in read_imports(current):
                basename = import_basename(name)
                if not basename or is_system_dll(basename):
                    continue
                key = basename.lower()
                if key in self._provided_files(base_dir):
                    continue
                source = self._find(basename)
                if not source:
                    missing.append((basename, os.path.basename(current)))
                    continue
                copied_name = os.path.basename(source)
                target = os.path.join(base_dir, copied_name)
                copy_file(source, target)
                self._provided_files(base_dir)[copied_name.lower()] = target
                self.needed.add(copied_name)
                self.copied.append(copied_name)
                queue.append((target, base_dir))
        if missing:
            raise PackError(
                "unresolved Windows DLL dependencies: %s; add the "
                "directory containing them to [build] lib_dirs or "
                "[qt] prefix (PATH is intentionally not searched, so the "
                "package does not depend on the build machine shell)"
                % _format_missing(missing))
        log("PE dependencies: %d DLL(s) copied from %d PE file(s), "
            "all imports resolved" % (len(self.needed), len(pe_files)))
        return self.needed

    def _pe_files(self):
        """递归列出 staging 中的 PE 文件。

        Returns:
            list[str]: 排序后的 PE 文件路径。
        """
        found = []
        if not os.path.isdir(self.destination):
            return found
        for base, dirs, files in os.walk(self.destination):
            dirs.sort()
            for name in sorted(files):
                path = os.path.join(base, name)
                if os.path.isfile(path) and is_pe(path):
                    found.append(path)
        return found

    def _runtime_directories(self, pe_files):
        """返回"子目录中的可执行工具"所在目录集合。

        Args:
            pe_files (list[str]): staging 中的 PE 文件列表。

        Returns:
            set[str]: 除主程序目录外、包含 exe 的目录。
        """
        directories = set()
        for path in pe_files:
            if not path.lower().endswith(".exe"):
                continue
            directory = os.path.dirname(path)
            if directory != self.app_dir:
                directories.add(directory)
        return directories

    def _base_dir(self, path, runtime_dirs):
        """返回某个 PE 文件的依赖应补齐到哪个目录。

        Args:
            path (str): PE 文件路径。
            runtime_dirs (set[str]): 子目录可执行工具所在目录集合。

        Returns:
            str: 依赖解析与复制使用的目录。
        """
        directory = os.path.dirname(path)
        if directory == self.app_dir:
            return self.app_dir
        if path.lower().endswith(".exe"):
            return directory
        if directory in runtime_dirs:
            return directory
        # 插件等由主进程加载的 DLL：Windows 从主程序目录开始查找依赖。
        return self.app_dir

    def _provided_files(self, base_dir):
        """返回某个目录已有文件的 ``小写文件名 → 路径`` 映射（带缓存）。

        Args:
            base_dir (str): 目录路径。

        Returns:
            dict[str, str]: 该目录下的文件名映射。
        """
        provided = self._provided.get(base_dir)
        if provided is None:
            provided = {}
            if os.path.isdir(base_dir):
                for name in os.listdir(base_dir):
                    path = os.path.join(base_dir, name)
                    if os.path.isfile(path):
                        provided[name.lower()] = path
            self._provided[base_dir] = provided
        return provided

    def _find(self, name):
        """在搜索目录里查找一个 DLL。

        Args:
            name (str): DLL 文件名。

        Returns:
            str: 找到的绝对路径；找不到返回空字符串。
        """
        lowered = name.lower()
        for directory in self.search_dirs:
            try:
                entries = os.listdir(directory)
            except OSError:
                continue
            # 用磁盘上的真实文件名，而不是导入表里的写法：Windows 文件系统
            # 大小写不敏感，``os.path.join(directory, name)`` 会"命中"一个
            # 磁盘上大小写不同的文件，于是包里的 DLL 名跟着导入表漂移
            # （LIBFOO.DLL vs libfoo.dll），在 POSIX 上解压/比对就对不上。
            match = None
            for entry in entries:
                if entry == name:
                    match = entry
                    break
                if match is None and entry.lower() == lowered:
                    match = entry
            if match is not None:
                path = os.path.join(directory, match)
                if os.path.isfile(path):
                    return path
        return ""


def _format_missing(missing):
    """把缺失依赖列表格式化为一行错误文本。

    Args:
        missing (list[tuple[str, str]]): ``(DLL 名, 引用它的文件)`` 列表。

    Returns:
        str: 去重排序后的缺失依赖说明。
    """
    unique = sorted(set(missing))
    details = ["%s (needed by %s)" % item for item in unique]
    return ", ".join(details)
