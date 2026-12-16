# -*- coding: utf-8 -*-
"""Qt 运行时部署的内部实现，不属于公开 API。

Linux 复制插件/翻译并生成 ``qt.conf``；Windows 调用 windeployqt；macOS 由
:mod:`cxx_tools.pkg.qt.macos` 调用 macdeployqt。平台无关部分（主版本识别、
enabled 语义）保持同一套规则。
"""

import os
import shutil

from ...common import host
from ..deps.pe import is_pe, read_imports
from ..layout import find_qmake, find_windeployqt
from ...common.log import log, warn
from ...common.fs import copy_file, copy_tree
from ...common.paths import ensure_dir
from ...common.errors import ConfigError
from ..errors import PackError


_WINDOWS_PLATFORM_PLUGINS = (
    "qoffscreen.dll", "qminimal.dll")


def windeployqt_command(executable, staging, app_path, translations,
                        qml_source=""):
    """构造 windeployqt 命令行。

    Args:
        executable (str): windeployqt 路径。
        staging (str): 部署目标目录（staging 根目录）。
        app_path (str): 待部署的可执行文件路径。
        translations (str): 配置的翻译目录；非空时保留翻译部署，
            为空时传 ``--no-translations`` 缩小包体。
        qml_source (str): QML 源码目录；非空时追加 ``--qmldir``，
            让 windeployqt 扫描嵌入式 QML 的 import。

    Returns:
        list[str]: 传给子进程的命令行。
    """
    command = [executable, "--release", "--dir", staging]
    if not translations:
        command.append("--no-translations")
    if qml_source:
        command.extend(["--qmldir", qml_source])
    command.append(app_path)
    return command


def supplement_platform_plugins(plugin_root, staging, names=None):
    """Windows：补齐 windeployqt 未默认部署的平台插件。

    windeployqt 通常只部署 ``qwindows.dll``；无显示/CI 环境用
    ``QT_QPA_PLATFORM=offscreen`` 或 ``minimal`` 时需要对应平台插件。这里从
    Qt 插件根目录的 ``platforms/`` 复制少量缺失插件，缺失不算错误（Qt 可能
    不提供该平台插件）。

    Args:
        plugin_root (str): Qt 插件根目录（包含 ``platforms/``）；为空时跳过。
        staging (str): staging 根目录。
        names (list[str]): 需要补充的插件文件名；None 时使用默认的
            ``qoffscreen.dll``/``qminimal.dll``。

    Returns:
        list[str]: 实际复制的插件文件名。
    """
    wanted = list(names) if names is not None else list(
        _WINDOWS_PLATFORM_PLUGINS)
    copied = []
    if not plugin_root:
        return copied
    source_dir = os.path.join(plugin_root, "platforms")
    target_dir = os.path.join(staging, "platforms")
    for raw in wanted:
        name = str(raw).strip()
        if not name:
            continue
        source = os.path.join(source_dir, name)
        if not os.path.isfile(source):
            continue
        target = os.path.join(target_dir, name)
        if os.path.isfile(target):
            continue
        ensure_dir(target_dir)
        copy_file(source, target)
        copied.append(name)
    return copied


class QtDeployer(object):
    """把 Qt 插件、翻译和 ``qt.conf`` 部署到安装目录。

    Args:
        config (Config): 项目配置。
        needed (set[str]): 已收集的动态库 soname 集合。
        app_dir (str): 应用安装根目录。
        plugin_dir (str): 应用插件目录。
        collector (DependencyCollector): 插件依赖收集器；Windows 上不使用。
        app_path (str): 已安装的可执行文件路径。
        commands (CommandPort): 执行 windeployqt 与 qmake 查询的命令端口。
    """

    def __init__(self, config, needed, app_dir, plugin_dir, collector,
                 app_path="", *, commands):
        """初始化 Qt 部署器。

        Args:
            config (Config): 项目配置。
            needed (set[str]): 已收集的动态库 soname 集合。
            app_dir (str): 应用安装根目录。
            plugin_dir (str): 应用插件目录。
            collector (DependencyCollector): 插件依赖收集器；Windows 上不使用。
            app_path (str): 已安装的可执行文件路径。
            commands (CommandPort): 执行 windeployqt 与 qmake 查询的命令端口。
        """
        self.config = config
        self.needed = needed
        self.app_dir = app_dir
        self.plugin_dir = plugin_dir
        self.collector = collector
        self.app_path = app_path
        self._commands = commands
        self.major = self._detect_major()

    def _detect_major(self):
        """判断 Qt 主版本。

        POSIX 看已收集的 soname；Windows 看可执行文件 PE 导入表里的
        ``Qt5Core.dll``/``Qt6Core.dll``。

        Returns:
            int: 5、6，或未检测到 Qt 时返回 0。
        """
        if host.is_windows():
            if not self.app_path or not is_pe(self.app_path):
                return 0
            for name in read_imports(self.app_path):
                lowered = name.lower()
                if lowered.startswith("qt5core"):
                    return 5
                if lowered.startswith("qt6core"):
                    return 6
            return 0
        for name in self.needed:
            if name.startswith("libQt5Core.so"):
                return 5
            if name.startswith("libQt6Core.so"):
                return 6
        return 0

    def deploy(self):
        """在应用链接 Qt 时部署 Qt 运行时文件。

        Returns:
            bool: 执行了 Qt 部署时返回 True，否则返回 False。

        Raises:
            ConfigError: Qt 插件/翻译目录配置无效或找不到。
            PackError: 必需插件缺失依赖。
        """
        if not self.major:
            return False
        enabled = self.config.get_choice("qt", "enabled")
        if enabled == "false":
            return False
        if host.is_windows():
            return self._deploy_windows()
        root = self._plugin_root()
        if not root:
            raise ConfigError("Qt plugins not found; set [qt] prefix")
        categories = ["platforms", "imageformats", "iconengines", "styles"]
        if any(name.startswith("libQt%dSql" % self.major) for name in self.needed):
            categories.append("sqldrivers")
        categories.extend(self.config.get_list("qt", "extra_plugins"))
        copied = self._copy_categories(root, categories)
        self._copy_translations()
        self._write_qt_conf()
        log("Qt plugins: %s" % ", ".join(sorted(copied)))
        return True

    def _deploy_windows(self):
        """用 windeployqt 在 Windows 上部署 Qt 运行时与插件。

        windeployqt 只了解 Qt 自身的依赖；MSYS2 的第三方 DLL 由之后的
        PE 导入闭包补齐。GUI 程序部署后校验 ``platforms/qwindows.dll``，避免
        windeployqt 静默失败产出不能启动的包，再补充 qoffscreen/qminimal
        平台插件（headless/CI 可用）；只链接 QtCore 等非 GUI 模块的控制台
        程序本来就没有平台插件，不据此报错。

        Returns:
            bool: 执行了部署时返回 True。

        Raises:
            ConfigError: 找不到 windeployqt。
            PackError: windeployqt 执行失败，或关键平台插件未部署。
        """
        executable = find_windeployqt(self.config,
                                       commands=self._commands)
        if not executable:
            raise ConfigError(
                "windeployqt not found; set [qt] windeployqt or "
                "[qt] prefix")
        deploy_dir = os.path.dirname(self.app_path) or self.app_dir
        translations = self.config.get("qt", "translations")
        qml_source = self.config.path("qt", "qmldir", "")
        command = windeployqt_command(
            executable, deploy_dir, self.app_path, translations, qml_source)
        self._commands.run(command)
        # windeployqt 只给 GUI 程序部署平台插件：Qt 控制台程序（只链接
        # QtCore/QtNetwork 等）合法地没有 platforms/ 目录。只有确认程序链接
        # 了 QtGui（或无 GUI 时插件却不存在）才把缺失插件当失败。
        plugin = os.path.join(deploy_dir, "platforms", "qwindows.dll")
        if os.path.isfile(plugin) or self._links_qt_gui():
            if not os.path.isfile(plugin):
                raise PackError(
                    "windeployqt did not deploy platforms/qwindows.dll "
                    "under %s; check the Qt installation and windeployqt "
                    "version" % deploy_dir)
            self._supplement_windows_plugins(deploy_dir)
        else:
            log("Qt GUI modules not linked; platform plugins not required")
        log("windeployqt: %s" % executable)
        return True

    def _links_qt_gui(self):
        """可执行文件是否直接链接了 Qt GUI（决定是否需要平台插件）。

        Returns:
            bool: 导入表里有 ``Qt5Gui``/``Qt6Gui`` 时返回 True。
        """
        if not self.app_path or not is_pe(self.app_path):
            return False
        for name in read_imports(self.app_path):
            lowered = name.lower()
            if lowered.startswith("qt5gui") or lowered.startswith("qt6gui"):
                return True
        return False

    def _supplement_windows_plugins(self, deploy_dir):
        """Windows：补充 headless/CI 需要的平台插件（qoffscreen/qminimal）。

        Qt 插件根目录优先用 ``[qt] plugins``，其次 ``<prefix>/share/qt6/plugins``
        与 ``<prefix>/plugins``，最后 ``qmake -query QT_INSTALL_PLUGINS``。
        ``[qt] platform_plugins`` 中显式的 ``.dll`` 名字也会一并补充；默认的
        Linux ``.so`` 名字在该平台被忽略。

        Args:
            deploy_dir (str): 可执行文件所在目录（插件部署到其 ``platforms/``
                子目录）。
        """
        root = self._plugin_root(windows=True)
        if not root:
            warn("Qt plugin root not found; qoffscreen/qminimal not deployed")
            return
        names = list(_WINDOWS_PLATFORM_PLUGINS)
        for item in self.config.get_list("qt", "platform_plugins"):
            if item.lower().endswith(".dll"):
                names.append(item)
        copied = supplement_platform_plugins(root, deploy_dir, names)
        if copied:
            log("Qt platform plugins added: %s" % ", ".join(sorted(copied)))

    def _explicit_plugin_root(self):
        """返回显式配置的 ``qt.plugins`` 目录。

        Returns:
            str | None: 配置了 ``qt.plugins`` 时返回其目录；未配置时返回 None。

        Raises:
            ConfigError: 显式配置的 ``qt.plugins`` 不是目录。
        """
        if not self.config.get("qt", "plugins"):
            return None
        path = self.config.path("qt", "plugins", "")
        if not os.path.isdir(path):
            raise ConfigError("qt.plugins is not a directory: %s" % path)
        return path


    def _query(self, key):
        """执行 ``qmake -query`` 查询一个 Qt 路径。

        Args:
            key (str): Qt 查询键名。

        Returns:
            str: 查询结果；qmake 不可用、执行失败或结果为空时返回空字符串。
        """
        qmake = find_qmake(self.config)
        if not qmake or not shutil.which(qmake):
            return ""
        rc, output = self._commands.run(
            [qmake, "-query", key], check=False)
        if rc != 0:
            return ""
        return output.strip().splitlines()[0].strip() if output.strip() else ""

    def _plugin_root(self, windows=False):
        """确定 Qt 插件根目录。

        POSIX 与 Windows 的查找顺序相同（显式 ``qt.plugins`` → ``qt.prefix``
        → ``qmake -query``），仅前缀下的候选子目录不同：Windows 的 Qt6 还
        可能把插件放在 ``share/qt6/plugins``。查询结果在 POSIX 上要求真实是
        目录；Windows 上原样返回，由后续复制步骤判断存在性。

        Args:
            windows (bool): True 时按 Windows 布局查找。

        Returns:
            str: 插件根目录；找不到时返回空字符串。

        Raises:
            ConfigError: 显式配置的 ``qt.plugins`` 不是目录。
        """
        explicit = self._explicit_plugin_root()
        if explicit is not None:
            return explicit
        prefix = self.config.path("qt", "prefix", "")
        if prefix:
            relatives = ((("share", "qt6", "plugins"), ("plugins",))
                         if windows else (("plugins",),))
            for relative in relatives:
                candidate = os.path.join(prefix, *relative)
                if os.path.isdir(candidate):
                    return candidate
        queried = self._query("QT_INSTALL_PLUGINS")
        if windows:
            return queried
        return queried if queried and os.path.isdir(queried) else ""

    def _copy_categories(self, root, categories):
        """复制指定类别的 Qt 插件并收集其依赖。

        Args:
            root (str): Qt 插件根目录。
            categories (list[str]): 需要复制的插件类别。

        Returns:
            set[str]: 成功复制的插件类别集合。

        Raises:
            ConfigError: 一个平台插件都没复制成功。
            PackError: 必需的平台插件 qxcb 缺少依赖。
        """
        copied = set()
        for category in categories:
            source_dir = os.path.join(root, category)
            if not os.path.isdir(source_dir):
                continue
            if category == "platforms":
                candidates = self.config.get_list("qt", "platform_plugins")
            else:
                candidates = sorted(os.listdir(source_dir))
            for name in candidates:
                if not name.endswith(".so"):
                    continue
                source = os.path.join(source_dir, name)
                if not os.path.isfile(source):
                    continue
                destination = os.path.join(self.plugin_dir, category, name)
                copy_file(source, destination)
                try:
                    self.collector.collect_path(destination)
                    copied.add(category)
                except PackError as exc:
                    if category == "platforms" and name.startswith("libqxcb"):
                        raise
                    warn("skip plugin %s: %s" % (name, exc))
                    os.unlink(destination)
        if "platforms" in categories and "platforms" not in copied:
            raise ConfigError(
                "no Qt platform plugin was deployed from %s" % root)
        return copied

    def _copy_translations(self):
        """复制 Qt 翻译文件到应用的 translations 目录。

        Raises:
            ConfigError: 显式配置的翻译目录不存在。
        """
        explicit = self.config.get("qt", "translations")
        source = (self.config.path("qt", "translations", "")
                  if explicit else self._query("QT_INSTALL_TRANSLATIONS"))
        if explicit and not os.path.isdir(source):
            raise ConfigError(
                "qt.translations is not a directory: %s" % source)
        if source and os.path.isdir(source):
            copy_tree(source, os.path.join(self.app_dir, "translations"))

    def _write_qt_conf(self):
        """在可执行文件旁生成 qt.conf 并写入相对 Paths 配置。"""
        # Qt 从可执行文件所在目录查找 qt.conf，而不是从包根目录查找。
        # Prefix 相对该目录，指向包含 plugins/、lib/ 和 translations/ 的目录。
        conf_dir = os.path.dirname(self.app_path) if self.app_path else self.app_dir
        prefix = os.path.relpath(self.app_dir, conf_dir).replace(os.sep, "/")
        ensure_dir(conf_dir)
        path = os.path.join(conf_dir, "qt.conf")
        # qt.conf 由 Qt 跨平台读取，统一用 LF（与路径分隔符统一用 / 同理）。
        with open(path, "w", encoding="utf-8", newline="\n") as stream:
            stream.write("[Paths]\n")
            stream.write("Prefix=%s\n" % prefix)
            stream.write("Plugins=plugins\n")
            stream.write("Libraries=lib\n")
            stream.write("Translations=translations\n")
