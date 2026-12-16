# -*- coding: utf-8 -*-
"""cxx_tools.pkg 的公开打包门面。

本模块只定义 :class:`Packager`：一次运行的编排（构建、依赖、Qt、RPATH、
包输出）与工作目录生命周期。预检/计划与结果报告分别在
:mod:`cxx_tools.pkg.preflight` 和 :mod:`cxx_tools.pkg.report` 中，它们都是内部实现。
"""

import os
import posixpath
import re
import tempfile

from ..common import host
from ..common.errors import ConfigError
from ..common.fs import remove_tree
from ..common.log import log, set_quiet, warn
from ..common.paths import ensure_dir
from . import preflight, report
from .build.builder import Builder
from .deps.collector import make_collector
from .deps.elf import is_elf, is_elf_executable
from .deps.pe import is_pe_executable
from .deps.macho import is_macho, is_macho_executable
from .errors import PackError
from .formats import (FORMATS, MACOS_FORMATS, WINDOWS_FORMATS,
                      _commit_packages,
                      _rollback_packages,
                      _write_packages_transaction,
                      validate_metadata)
from .formats.context import PackageContext
from .layout import detect_arch, package_names
from .qt.deployer import QtDeployer
from .deps.macos import bundle_root
from .qt.macos import deploy_macos_qt
from .support.run import CommandPort
from .stage.stager import Stager

# 包文件名里的非法字符：name/version 会直接拼进 dist 下的文件名，含路径
# 分隔符时产物会写到不存在的子目录甚至逃出 dist（"../evil"）。
_WINDOWS_INVALID_FILENAME_CHARS = frozenset('<>:"|?*')


def _validate_package_component(label, value):
    """校验会拼进包文件名的 name/version 片段。

    Args:
        label (str): 配置项名称，用于错误信息。
        value (str): 待校验的值。

    Raises:
        ConfigError: 空值、含路径分隔符、"."/".."、控制字符，或（Windows
            宿主上）含 Windows 文件名非法字符。Windows 的非法字符在 POSIX
            文件名里合法（例如 deb 版本的 epoch "2:"），因此只在 Windows
            宿主上拒绝。
    """
    if not value:
        raise ConfigError("%s is required" % label)
    if value in (".", "..") or "/" in value or "\\" in value:
        raise ConfigError(
            "%s must be a file-name-safe component (no path separators, no "
            "'.'/'..'): %r" % (label, value))
    if any(ord(char) < 32 for char in value):
        raise ConfigError(
            "%s must not contain control characters: %r" % (label, value))
    if host.is_windows():
        invalid = [char for char in value
                   if char in _WINDOWS_INVALID_FILENAME_CHARS]
        if invalid:
            raise ConfigError(
                "%s contains characters invalid in Windows file names: %r"
                % (label, value))


__all__ = ["Packager"]


class Packager(object):
    """根据 :class:`Config` 构建并打包一个 C++ 项目。

    除输出目录和临时工作树外，实例在多次 :meth:`run` 调用之间不保存业务状态。
    宿主平台决定依赖收集、Qt 部署与包格式：Linux 用 ELF/readelf/ldd 与
    tar.gz/run/deb/rpm，Windows 用 PE 导入闭包、windeployqt 与 tar.gz/zip，
    macOS 用 Mach-O/install_name_tool、macdeployqt 与 tar.gz/zip/dmg。

    Args:
        config (Config): 已加载的项目配置。
        quiet (bool): 为 True 时只输出警告和错误。
        keep_work (bool): 成功和失败都保留工作目录。
        commands (CommandPort | None): 外部命令执行端口；None 表示真实执行。
            传入替身可换执行策略（例如只记录不执行），不必替换模块全局。
    """

    def __init__(self, config, quiet=False, keep_work=False, *, commands=None):
        """初始化打包门面。

        构造过程只做配置校验。``quiet`` 会写入进程级的日志状态，影响本进程
        后续所有工具消息（见 :func:`cxx_tools.common.log.set_quiet`）。

        Args:
            config (Config): 已加载的项目配置。
            quiet (bool): 为 True 时只输出警告和错误。
            keep_work (bool): 成功和失败都保留工作目录。
            commands (CommandPort | None): 外部命令执行端口；None 表示真实执行。

        Raises:
            ConfigError: 项目名、安装目录或包格式配置不合法，或包格式在
                当前平台不支持。
        """
        self._config = config
        self._commands = CommandPort() if commands is None else commands
        self._jobs = config.get_int("build", "jobs")
        self._name = config.name
        set_quiet(quiet)
        self._keep_work = bool(keep_work)
        if not self._name:
            raise ConfigError("[project] name is required")
        self._version = config.version
        # name/version 拼进 dist 下的包文件名：含路径分隔符会写到不存在的
        # 子目录或逃出输出目录，必须在创建 dist/工作目录之前拒绝。
        _validate_package_component("[project] name", self._name)
        _validate_package_component("[project] version", self._version)
        self._out_dir = config.path("package", "out_dir", "dist")
        # 每次运行独占一个工作目录。
        #
        # 目录名带随机后缀、由 mkdtemp 排他创建：两个实例同时跑（并行任务、
        # 或有人在同一个共享目录上打包）时互不干扰，后启动的不会删掉先启动的
        # 暂存内容，产物与 SHA256SUMS 也不会互相覆盖。
        self._work_dir = None
        self._stage_root = None
        self._install_dir = os.path.normpath(
            config.get("package", "install_dir") or "")
        if host.is_windows():
            # Windows 包是自包含目录：包内布局就是 staging 根目录，
            # install_dir 只允许为空或 "."（不沿用 Linux 的 /opt/<name>）。
            if self._install_dir not in ("", "."):
                raise ConfigError(
                    "[package] install_dir must be empty or '.' on Windows: "
                    "Windows packages are self-contained (staging root)")
            self._install_dir = ""
        else:
            self._install_dir = (
                config.get("package", "install_dir") or
                ("/opt/" + self._name))
            if not self._install_dir.startswith("/"):
                raise ConfigError("[package] install_dir must be absolute")
            # 只判"绝对路径"不够：/../opt/app 也是绝对路径，但 normpath 之后
            # 会跳回根之外，暂存目录跟着飞出 stage_root——打出来的包是空的，
            # 而工具照样打印 done、写校验和。路径必须在写任何东西之前收敛。
            # 用 posixpath：install_dir 是目标机上的 POSIX 路径，在 Windows 宿主
            # 上（含测试里的 POSIX 分支模拟）不能被 ntpath 改写成反斜杠形式。
            normalized = posixpath.normpath(self._install_dir)
            if (normalized != self._install_dir or
                    ".." in self._install_dir.split("/")):
                raise ConfigError(
                    "[package] install_dir must be a normalized absolute "
                    "path without '..': %s" % self._install_dir)
            self._install_dir = normalized
        configured = config.get_list("package", "formats")
        if not configured:
            raise ConfigError(
                "[package] formats must contain at least one package format")
        self._formats = configured
        if host.is_windows():
            allowed = WINDOWS_FORMATS
        elif host.is_macos():
            allowed = MACOS_FORMATS
        else:
            allowed = tuple(FORMATS)
        for item in self._formats:
            if item not in FORMATS:
                raise ConfigError("unsupported package format: %s" % item)
            if item not in allowed:
                platform_name = ("Windows" if host.is_windows()
                                 else "macOS" if host.is_macos() else "Linux")
                raise ConfigError(
                    "package format '%s' is not supported on %s; use %s"
                    % (item, platform_name, " or ".join(allowed)))
        # 包名/版本等格式相关的元数据在创建 dist/工作目录之前校验。
        validate_metadata(self._config, self._formats)
        max_glibc = config.get("package", "max_glibc")
        if max_glibc and not re.match(r"^\d+\.\d+$", max_glibc):
            raise ConfigError("[package] max_glibc must be like 2.28")
        self._no_build = config.get_bool("build", "no_build")

    def run(self):
        """执行构建、运行时依赖收集和包输出。

        创建输出目录前先做与 ``--check-config`` 相同的配置/路径校验，配置或
        路径错误不会留下空的 ``dist`` 或工作目录。

        Returns:
            list[str]: 已生成的包文件路径列表。

        Raises:
            ConfigError: 配置、路径或外部工具不满足。
            PackError: 构建、依赖收集、Qt 部署或包输出失败。
        """
        preflight.validate_paths(self._config, self._no_build)
        return self._execute(self._package)

    def list_package(self):
        """构建 staging 并打印 manifest，不生成安装包。

        与 :meth:`run` 一样在创建输出目录前先校验配置与路径。

        Returns:
            None: 本方法不产出文件；包名只写入日志。

        Raises:
            ConfigError: 配置、路径或外部工具不满足。
            PackError: 构建、依赖收集、Qt 部署或文件系统操作失败。
        """
        preflight.validate_paths(self._config, self._no_build)
        return self._execute(self._list_once)

    def check_config(self):
        """校验配置、路径和工具，不构建、不创建 staging。

        路径规则与 :meth:`run` 共用同一批函数（构建系统识别、``.pro`` 选择、
        交叉路径、Qt 目录、额外文件解析）；工具可用性在运行期由实际调用点
        按需检查，这里额外把本次需要的工具一并查出来。

        Returns:
            None: 校验通过时不产生副作用。

        Raises:
            ConfigError: 配置、路径或所需外部工具不满足。
        """
        preflight.validate(self._config, self._formats, self._no_build,
                           commands=self._commands)

    def plan(self):
        """打印解析后的打包计划，不创建任何文件。

        Returns:
            None: 计划只写入日志，不产生文件。

        Raises:
            ConfigError: 构建系统无法识别，或配置值不合法。
        """
        preflight.print_plan(
            self._config, self._formats, self._no_build, self._jobs,
            self._install_dir, commands=self._commands)

    def _package(self):
        """构建 staging 并写出全部包与校验和。

        Returns:
            list[str]: 已生成的包文件路径列表。
        """
        stager = self._stage()
        if host.is_linux():
            report.check_glibc(self._config, self._stage_root,
                               enforce=True, commands=self._commands)
        arch = detect_arch(self._config, stager.app_path,
                           commands=self._commands)
        ctx = PackageContext(
            name=self._name, version=self._version,
            stage_root=self._stage_root, work_dir=self._work_dir,
            out_dir=self._out_dir, install_dir=self._install_dir,
            arch=arch,
            depends=", ".join(self._config.get_list("package", "depends")),
            description=(self._config.get("package", "description")
                         or self._name),
            maintainer=(self._config.get("package", "maintainer").strip()
                        or "unknown"),
            license=self._config.get("package", "license"),
            extra_paths=stager.extra_paths, commands=self._commands)
        created, backups = _write_packages_transaction(ctx, self._formats)
        try:
            self._write_checksums(created)
        except BaseException:
            # 校验和失败：先删本次新产物，再把运行前的同名旧产物移回。
            # 事务入口把备份交回这里，正是为了这条回滚路径；若在写包返回前
            # 就删掉备份，旧产物会永久丢失。
            _rollback_packages(created, backups)
            raise
        _commit_packages(backups)
        log("done: %s" % ", ".join(created))
        return created

    def _write_checksums(self, created):
        """写 SHA256SUMS；失败时抛出可操作的打包错误。

        文档承诺"失败运行不会在 ``out_dir`` 留下没有 SHA256SUMS 的半成品"：
        包已经写出、校验和写失败（磁盘满、``out_dir`` 只读、并发删除等）时
        不能就这样结束。回滚（删除本次产物并恢复运行前的同名旧产物）由
        :meth:`_package` 统一执行：备份句柄在这里拿不到，只有调用方持有。

        Args:
            created (list[str]): 本次已成功写出的包文件路径。

        Raises:
            PackError: 校验和写入失败（附带原因与处理建议）。
        """
        try:
            report.write_checksums(self._config, self._out_dir, created)
        except OSError as exc:
            raise PackError(
                "cannot write SHA256SUMS under %s: %s; removed the %d "
                "package(s) written by this run so out_dir is never left with "
                "packages missing checksums (check free disk space and write "
                "permission, or set [package].checksums = false to skip "
                "checksums)" % (self._out_dir, exc, len(created)))

    def _list_once(self):
        """构建 staging 并打印 manifest 与将要生成的包名。"""
        stager = self._stage()
        if host.is_linux():
            report.check_glibc(self._config, self._stage_root,
                               enforce=False, commands=self._commands)
        arch = detect_arch(self._config, stager.app_path,
                           commands=self._commands)
        report.print_manifest(self._stage_root)
        for name in package_names(self._config, arch, self._formats):
            log("package: %s" % name)

    def _stage(self):
        """执行构建、依赖收集、Qt 部署和 RPATH 修复（按宿主平台分支）。

        Linux：ELF 依赖闭包 → Qt 插件/翻译 → RPATH。
        Windows：windeployqt → PE 导入闭包补齐第三方 DLL（无 RPATH）。
        macOS：macdeployqt → Mach-O 依赖闭包与 install name 重写（无 RPATH）。

        Returns:
            Stager: 已完成 staging 的对象。

        Raises:
            ConfigError: 构建工具、Qt 路径或额外文件配置不满足。
            PackError: 构建、依赖解析、Qt 部署或 RPATH 处理失败。
        """
        stager = Stager(self._stage_root, self._install_dir,
                        commands=self._commands)
        stager.prepare()
        builder = Builder(self._config, stager, self._name,
                          self._no_build, self._jobs,
                          commands=self._commands)
        builder.build()
        stager.copy_extra(self._config)
        # 先确认拿到的是本平台可执行文件，再做依赖分析：否则 readelf/PE 解析
        # 会对着一个脚本报一句看不懂的错，真正的结论埋在几十行之后。
        self._require_native_executable(stager)
        if host.is_windows():
            self._deploy_windows(stager)
        elif host.is_macos():
            self._deploy_macos(stager)
        else:
            self._deploy_linux(stager)
        # 构建/安装规则可能把指向构建机路径的绝对符号链接带进 staging：
        # 写包前统一归一（目标机安装树内的改相对链接，安装树之外的拒绝），
        # 保证所有包格式内容一致、不泄漏构建机路径、不混入宿主文件内容。
        stager.normalize_links()
        return stager

    def _require_native_executable(self, stager):
        """确认暂存的可执行文件符合宿主平台格式。

        Args:
            stager (Stager): 已完成构建的暂存管理器。

        Raises:
            ConfigError: no_build 模式下用户指定的入口格式不对。
            PackError: 构建产物不是本平台可执行文件。
        """
        if host.is_windows():
            valid = is_pe_executable(stager.app_path)
            description = "a PE executable (EXE, not DLL)"
        elif host.is_macos():
            valid = is_macho_executable(stager.app_path)
            description = ("a Mach-O executable (MH_EXECUTE; the executable "
                           "bit must be set)")
        else:
            valid = is_elf_executable(stager.app_path)
            description = ("an executable ELF (EXE/PIE, not a shared "
                           "library; the executable bit must be set)")
        if valid:
            return
        if self._no_build:
            # 预编译入口由用户配置指定：这是配置错误（与 --check-config
            # 同一结论、同一退出码），不是构建/打包执行失败。
            raise ConfigError(
                "build.binary is not %s: %s"
                % (description,
                   self._config.path("build", "binary", "")))
        raise PackError("[build] binary is not %s: %s"
                        % (description, stager.app_path))

    def _deploy_linux(self, stager):
        """Linux：ELF 依赖闭包、Qt 部署与 RPATH 修复。

        Args:
            stager (Stager): 已完成构建的暂存管理器。
        """
        collector = make_collector(self._config, stager,
                                   commands=self._commands)
        collector.collect()
        # 主程序之外的 ELF（package.files/dirs 带进来的工具、辅助程序、
        # 插件库）也要做依赖闭包；只看 app_path 会打出缺少依赖的“成功”包。
        for base, dirs, files in os.walk(stager.root):
            dirs.sort()
            for name in sorted(files):
                path = os.path.join(base, name)
                if path == stager.app_path or not os.path.isfile(path):
                    continue
                if is_elf(path):
                    collector.collect_path(path)
        QtDeployer(self._config, collector.needed, stager.app_dir,
                   stager.plugin_dir, collector, stager.app_path,
                   commands=self._commands).deploy()
        stager.fix_rpath()

    def _deploy_macos(self, stager):
        """macOS：Mach-O 依赖闭包与 install name 重写。

        macOS 不使用 ELF 的 RPATH；依赖收集器把非系统 dylib 复制进
        staging，并用 ``@loader_path`` 改写 install name。链接 Qt 时先调用
        ``macdeployqt`` 把 Qt framework/插件放进 ``.app``，再由收集器补齐
        非 Qt 依赖。

        Args:
            stager (Stager): 已完成构建的暂存管理器。
        """
        deploy_macos_qt(self._config, stager.app_path,
                        commands=self._commands)
        lib_dir = stager.lib_dir
        bundle = bundle_root(stager.app_path)
        if bundle:
            lib_dir = os.path.join(bundle, "Contents", "Frameworks")
            log("bundle frameworks: %s" % os.path.relpath(
                lib_dir, stager.root))
        collector = make_collector(
            self._config, stager, commands=self._commands,
            lib_dir=lib_dir)
        collector.collect()
        for base, dirs, files in os.walk(stager.root):
            dirs.sort()
            for name in sorted(files):
                path = os.path.join(base, name)
                if path == stager.app_path or not os.path.isfile(path):
                    continue
                if is_macho(path):
                    collector.collect_path(path)

    def _deploy_windows(self, stager):
        """Windows：windeployqt 部署 Qt 运行时后补齐 PE 依赖闭包。

        windeployqt 假设 ``--dir`` 就是可执行文件所在目录（Qt 从主程序旁边
        查找 DLL 与 ``platforms/``）。CMake 带 install 规则时主程序可能装在
        ``bin/``，因此部署目录取可执行文件所在目录，而不是 staging 根目录。

        Args:
            stager (Stager): 已完成构建的暂存管理器。
        """
        deploy_dir = os.path.dirname(stager.app_path) or stager.app_dir
        QtDeployer(self._config, set(), deploy_dir,
                   os.path.join(deploy_dir, "plugins"), None,
                   stager.app_path, commands=self._commands).deploy()
        collector = make_collector(self._config, stager,
                                   commands=self._commands)
        collector.collect()

    def _execute(self, operation):
        """在一个独占工作目录中执行一次操作，并统一收尾。

        成功和失败都走这里：``run()`` 与 ``list_package()`` 各写一份
        try/except/cleanup 时，只改一处就会出现"没清理却打印已保留"的分歧。

        Args:
            operation (callable): 无参操作，返回值原样透传。

        Returns:
            object: ``operation`` 的返回值，原样透传。

        Raises:
            ConfigError: 工作目录无法创建。
            PackError: 文件系统错误（收敛为公开异常）或操作本身失败。
        """
        self._begin_work()
        try:
            result = operation()
        except OSError as exc:
            self._cleanup_work("work dir kept for inspection")
            raise PackError("filesystem error: %s" % exc)
        except BaseException:
            # KeyboardInterrupt/SystemExit 不是 Exception：Ctrl-C 也必须走同
            # 一条收尾路径，否则工作目录会留在 dist/ 里。
            self._cleanup_work("work dir kept for inspection")
            raise
        self._cleanup_work("work dir kept")
        return result

    def _begin_work(self):
        """打印项目信息并创建本次运行独占的工作目录。"""
        log("project=%s version=%s install_dir=%s" % (
            self._name, self._version,
            self._install_dir or "(staging root)"))
        self._prepare_work_dir()

    def _cleanup_work(self, kept_message):
        """按 keep_work 决定保留还是删除工作目录。

        清理失败只告警，不覆盖本次运行的成功/失败结论，也不让 OSError 越过
        公开异常契约。

        Args:
            kept_message (str): 保留工作目录时打印的说明，区分成功与失败。
        """
        if self._keep_work:
            log("%s: %s" % (kept_message, self._work_dir))
            return
        try:
            remove_tree(self._work_dir)
        except OSError as exc:
            warn("cannot remove work dir %s: %s" % (self._work_dir, exc))

    def _prepare_work_dir(self):
        """创建本次打包独占的工作目录。

        目录由 tempfile.mkdtemp 独占创建，不需要也不应该再删一次。放在这里
        而不是构造函数里：构造函数不该产生文件系统副作用，而且 out_dir 可能
        尚未创建。

        Raises:
            ConfigError: out_dir 无法创建。
        """
        try:
            ensure_dir(self._out_dir)
            self._work_dir = tempfile.mkdtemp(
                prefix=".cxx_pkg-work-", dir=self._out_dir)
        except OSError as exc:
            raise ConfigError(
                "cannot create work directory under %s: %s"
                % (self._out_dir, exc))
        self._stage_root = os.path.join(self._work_dir, "stage")
