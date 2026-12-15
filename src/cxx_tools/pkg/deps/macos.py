# -*- coding: utf-8 -*-
"""macOS Mach-O 运行时依赖收集。

与 Linux 的 ELF 收集器目标相同：把可执行文件依赖的非系统 dylib 复制进
staging，并把二进制里的 install name 改成可随包移动的相对路径。区别是
Mach-O 没有 ``$ORIGIN``/DT_RPATH，使用 ``@loader_path``/``@rpath``，并且
修改二进制必须调用系统自带的 ``install_name_tool``。

本模块只处理普通 Mach-O 可执行文件/动态库；第三方 ``.framework`` 目录
按文件依赖处理（保留 basename），系统 framework（``/System/Library``、
``/Library/Frameworks``）不打包。
"""

import os
import shutil

from ...common import host
from ...common.errors import ConfigError
from ...common.log import log
from ...common.paths import ensure_dir
from ..errors import PackError
from .macho import is_macho, macho_info


# 系统自带的 dylib/framework 不随应用分发。
_SYSTEM_PREFIXES = (
    "/usr/lib/",
    "/System/Library/",
    "/Library/Frameworks/",
)


def is_system_dylib(path):
    """判断 Mach-O 依赖是否属于 macOS 系统库。

    Args:
        path (str): install name 或解析后的路径。

    Returns:
        bool: 属于系统路径时返回 True。
    """
    return any(path.startswith(prefix) for prefix in _SYSTEM_PREFIXES)


def _normalize(value):
    """把路径统一成 install_name_tool 接受的斜杠形式。"""
    return value.replace(os.sep, "/")


def bundle_root(path):
    """从 ``.app`` 内的可执行文件或 Frameworks 目录反推 ``.app`` 根。

    Args:
        path (str): ``.app/Contents/MacOS/<exe>`` 或
            ``.app/Contents/Frameworks`` 下的路径。

    Returns:
        str: ``.app`` 根路径；不在 bundle 内时返回空串。
    """
    normalized = os.path.realpath(path).replace(os.sep, "/")
    for marker in (".app/Contents/MacOS", ".app/Contents/Frameworks"):
        if marker in normalized:
            return normalized.split(marker, 1)[0] + ".app"
    return ""


class MachODependencyCollector(object):
    """收集 Mach-O 依赖并复制到 staging。"""

    def __init__(self, config, lib_dir, app_path="", *, commands):
        """初始化。

        Args:
            config (Config): 项目配置。
            lib_dir (str): 依赖复制目录。
            app_path (str): 主可执行文件路径。
            commands (CommandPort): 执行 install_name_tool 的命令端口。
        """
        self.config = config
        self.lib_dir = lib_dir
        self.app_path = app_path
        self._commands = commands
        self._tool = None
        self.needed = set()
        self._copied = {}
        self._origins = {}
        self._ids_set = set()
        self._bundle = bundle_root(lib_dir)

    def _inside_bundle(self, path):
        """判断路径是否已经在 .app 内部。"""
        if not self._bundle:
            return False
        real = os.path.realpath(path)
        return real == self._bundle or real.startswith(self._bundle + os.sep)

    def collect(self):
        """收集主可执行文件的依赖闭包。"""
        if not self.app_path:
            raise PackError("dependency collection requires an executable")
        if not is_macho(self.app_path):
            raise PackError(
                "dependency collection requires a Mach-O executable: %s"
                % self.app_path)
        self._collect_closure(self.app_path)
        return self.needed

    def collect_path(self, path):
        """收集额外一个 Mach-O 对象（辅助程序/插件）的依赖。"""
        if not is_macho(path):
            return self.needed
        self._collect_closure(path)
        return self.needed

    def _tool_path(self):
        """返回 install_name_tool，缺失时按配置错误报告。"""
        if self._tool:
            return self._tool
        self._tool = shutil.which("install_name_tool")
        if not self._tool:
            raise ConfigError(
                "install_name_tool not found; required to bundle Mach-O "
                "dependencies")
        return self._tool

    def _collect_closure(self, start):
        """遍历依赖闭包。"""
        queue = [start]
        seen = set()
        while queue:
            current = queue.pop(0)
            real = os.path.realpath(current)
            if real in seen:
                continue
            seen.add(real)
            info = macho_info(current)
            if info is None:
                raise PackError("cannot parse Mach-O file: %s" % current)
            for dependency in info.dependencies:
                if is_system_dylib(dependency):
                    continue
                source = self._resolve(dependency, current, info)
                if self._inside_bundle(source):
                    # macdeployqt 已经把 Qt framework 放进 .app；不要把它
                    # 当成外部 dylib 再复制/改名一次。
                    continue
                destination = self._copy_dependency(source)
                self._rewrite_dependency(current, dependency, destination)
                queue.append(destination)
        # 每个包内对象自身只保留 @loader_path 相对引用；ID 也改成相对
        # 路径，避免其它二进制再按构建机绝对路径找它。
        for path in list(self._copied.values()):
            real = os.path.realpath(path)
            if real not in self._ids_set:
                self._ids_set.add(real)
                self._set_id(path)

    def _resolve(self, dependency, current, info):
        """把 install name 解析为宿主上的真实文件路径。"""
        if dependency.startswith("@executable_path/"):
            candidate = os.path.join(
                os.path.dirname(self.app_path),
                dependency[len("@executable_path/"):])
            return self._existing(candidate, dependency)
        if dependency.startswith("@loader_path/"):
            tail = dependency[len("@loader_path/"):]
            candidate = os.path.join(os.path.dirname(current), tail)
            if os.path.isfile(candidate):
                return os.path.realpath(candidate)
            # 被复制到 lib/Frameworks 后，@loader_path 指向新目录；依赖可能
            # 还留在原始目录或配置的 lib_dirs 里（与 @rpath 分支保持一致的
            # 兜底搜索顺序：新目录 → 原目录 → 配置目录）。
            origin = self._origins.get(os.path.realpath(current))
            if origin:
                candidate = os.path.join(os.path.dirname(origin), tail)
                if os.path.isfile(candidate):
                    return os.path.realpath(candidate)
            for base in self._config_lib_dirs():
                candidate = os.path.join(base, tail)
                if os.path.isfile(candidate):
                    return os.path.realpath(candidate)
            raise PackError(
                "unresolved dependency %s (resolved as %s)" % (
                    dependency,
                    os.path.join(os.path.dirname(current), tail)))
        if dependency.startswith("@rpath/"):
            tail = dependency[len("@rpath/"):]
            for base in self._rpath_dirs(current, info):
                candidate = os.path.join(base, tail)
                if os.path.isfile(candidate):
                    return os.path.realpath(candidate)
            raise PackError(
                "unresolved @rpath dependency %s of %s" % (dependency, current))
        if os.path.isabs(dependency):
            return self._existing(dependency, dependency)
        return self._existing(
            os.path.join(os.path.dirname(current), dependency), dependency)

    def _existing(self, candidate, original):
        """确认候选路径存在并返回 realpath。"""
        if os.path.isfile(candidate):
            return os.path.realpath(candidate)
        raise PackError(
            "unresolved dependency %s (resolved as %s)" % (original, candidate))

    def _rpath_dirs(self, current, info):
        """展开一个二进制的 @rpath 搜索目录。"""
        search = []
        for rpath in info.rpaths:
            if rpath == "@executable_path":
                search.append(os.path.dirname(self.app_path))
            elif rpath.startswith("@executable_path/"):
                search.append(os.path.join(
                    os.path.dirname(self.app_path),
                    rpath[len("@executable_path/"):]))
            elif rpath == "@loader_path":
                search.append(os.path.dirname(current))
            elif rpath.startswith("@loader_path/"):
                search.append(os.path.join(
                    os.path.dirname(current),
                    rpath[len("@loader_path/"):]))
            elif os.path.isabs(rpath):
                search.append(rpath)
        origin = self._origins.get(os.path.realpath(current))
        if origin:
            # 被复制到 lib 目录的库，解析它自己的 @rpath 时仍要能回看
            # 依赖的原始目录（依赖可能还没被复制到新位置）。
            search.append(os.path.dirname(origin))
        search.extend(self._config_lib_dirs())
        search.append(self.lib_dir)
        return [os.path.realpath(item) for item in search]

    def _config_lib_dirs(self):
        """配置里的 build/package lib_dirs，以及 build_dir 下的 lib 目录。"""
        from ..layout import config_lib_dirs, unique_dirs

        dirs = []
        dirs.extend(config_lib_dirs(self.config, "build"))
        dirs.extend(config_lib_dirs(self.config, "package"))
        build_dir = self.config.path("build", "build_dir", "build")
        if build_dir and os.path.isdir(build_dir):
            dirs.append(build_dir)
            for base, _dirs, _files in os.walk(build_dir):
                if os.path.basename(base) in ("lib", "lib64"):
                    dirs.append(base)
        return unique_dirs(dirs)

    def _copy_dependency(self, source):
        """复制依赖到 lib/Frameworks，返回包内文件路径。"""
        normalized = source.replace(os.sep, "/")
        framework = ""
        marker = ".framework/"
        if marker in normalized:
            head, tail = normalized.split(marker, 1)
            framework = head.rsplit("/", 1)[-1] + ".framework"
            source_root = head + ".framework"
            destination_root = os.path.join(self.lib_dir, framework)
            destination = os.path.join(destination_root, *tail.split("/"))
            key = os.path.realpath(destination)
            if key in self._copied:
                return self._copied[key]
            if os.path.abspath(source_root) != os.path.abspath(
                    destination_root):
                try:
                    # 必须保留符号链接：macOS framework 的
                    # ``Versions/Current``、``Foo.framework/Foo`` 都是相对
                    # 链接。按实体复制会得到两份内容（体积翻倍），并破坏
                    # code signature 与 ``Versions/Current`` 的版本跳转语义。
                    shutil.copytree(os.path.realpath(source_root),
                                    destination_root, symlinks=True,
                                    dirs_exist_ok=True)
                except OSError as exc:
                    raise PackError(
                        "cannot copy framework %s: %s" % (source_root, exc))
            self.needed.add(framework)
            self._copied[key] = destination
            self._origins[key] = os.path.realpath(source)
            log("bundle %s" % framework)
            return destination
        basename = os.path.basename(source)
        if basename in self._copied:
            return self._copied[basename]
        destination = os.path.join(self.lib_dir, basename)
        ensure_dir(self.lib_dir)
        if os.path.abspath(source) != os.path.abspath(destination):
            try:
                shutil.copy2(os.path.realpath(source), destination)
            except OSError as exc:
                raise PackError(
                    "cannot copy dependency %s: %s" % (source, exc))
        self.needed.add(basename)
        self._copied[basename] = destination
        self._origins[os.path.realpath(destination)] = os.path.realpath(source)
        log("bundle %s" % basename)
        return destination

    def _rewrite_dependency(self, current, old, target):
        """把当前二进制的旧依赖名改成包内相对路径。"""
        new = _normalize("@loader_path/" + os.path.relpath(
            target, os.path.dirname(current)))
        if old == new:
            return
        self._run(["-change", old, new, current])

    def _set_id(self, path):
        """改写动态库自身的 install name。"""
        new = _normalize("@loader_path/" + os.path.basename(path))
        self._run(["-id", new, path])

    def _run(self, args):
        """调用 install_name_tool。"""
        self._commands.run([self._tool_path()] + list(args))


def make_collector(config, stager, *, commands):
    """按宿主平台创建 Mach-O 依赖收集器。"""
    if not host.is_macos():
        raise PackError("macOS dependency collector on non-macOS host")
    return MachODependencyCollector(
        config, stager.lib_dir, stager.app_path, commands=commands)
