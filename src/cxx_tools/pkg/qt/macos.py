# -*- coding: utf-8 -*-
"""macOS Qt 运行时部署：调用 Qt 自带的 macdeployqt。"""

import os
import shutil

from ...common import host
from ...common.errors import ConfigError
from ...common.log import log
from ..deps.macho import macho_info
from ..deps.macos import bundle_root


def qt_major_from_macho(app_path):
    """从 Mach-O 依赖名识别 Qt 主版本。

    Args:
        app_path (str): 主可执行文件。

    Returns:
        int: 5、6；未链接 Qt 时返回 0。
    """
    info = macho_info(app_path)
    if info is None:
        return 0
    for name in info.dependencies:
        base = os.path.basename(name)
        if "Qt6Core" in name or base.startswith("Qt6Core"):
            return 6
        if "Qt5Core" in name or base.startswith("Qt5Core"):
            return 5
        # macOS 的 framework 名不带主版本（QtCore.framework）；Qt5 的
        # framework 内层是 Versions/5，Qt6/通用构建是 Versions/A。
        if "QtCore.framework" in name or base.startswith("QtCore"):
            return 5 if "/Versions/5/" in name else 6
    return 0


def find_macdeployqt(config):
    """解析 macdeployqt 路径。

    查找顺序：``[qt] macdeployqt`` > ``[qt] prefix/bin/macdeployqt`` > PATH。
    """
    explicit = config.get("qt", "macdeployqt")
    if explicit:
        found = shutil.which(explicit)
        if found:
            return found
        return explicit if os.path.isfile(explicit) else ""
    prefix = config.path("qt", "prefix", "")
    if prefix:
        for name in ("macdeployqt", "macdeployqt6"):
            candidate = os.path.join(prefix, "bin", name)
            if os.path.isfile(candidate):
                return candidate
    return shutil.which("macdeployqt") or ""


def macdeployqt_command(executable, bundle):
    """构造 macdeployqt 命令行。

    macdeployqt 默认不签名；只有显式 ``-codesign`` 才会调用 codesign。
    正式签名/公证应由发布流水线在打包后单独完成。
    """
    return [executable, bundle, "-always-overwrite"]


def deploy_macos_qt(config, app_path, *, commands):
    """在 macOS 上部署 Qt 运行时。

    Args:
        config (Config): 项目配置。
        app_path (str): 主可执行文件。
        commands (CommandPort): 执行 macdeployqt 的命令端口。

    Returns:
        bool: 执行了部署时返回 True；未链接 Qt 或禁用 Qt 时返回 False。

    Raises:
        ConfigError: 链接了 Qt 但没有 ``.app`` bundle 或找不到 macdeployqt。
    """
    if not host.is_macos():
        return False
    if config.get_choice("qt", "enabled") == "false":
        return False
    major = qt_major_from_macho(app_path)
    if not major:
        return False
    bundle = bundle_root(app_path)
    if not bundle:
        raise ConfigError(
            "macOS Qt packaging requires an .app bundle (install the target "
            "with CMake BUNDLE/MACOSX_BUNDLE or qmake app_bundle); current "
            "binary: %s" % app_path)
    executable = find_macdeployqt(config)
    if not executable:
        raise ConfigError(
            "macdeployqt not found; set [qt] macdeployqt or [qt] prefix")
    commands.run(macdeployqt_command(executable, bundle))
    _ensure_frameworks_rpath(app_path, commands)
    log("macdeployqt: %s" % executable)
    return True


def _ensure_frameworks_rpath(app_path, commands):
    """确保主程序能通过 @rpath 找到 Contents/Frameworks。

    Qt 的 macdeployqt 在部分 CMake 产物上只复制 framework，不会给主程序
    补 LC_RPATH；缺它时 dyld 报 "no LC_RPATH's found"。这里幂等补一次。

    Args:
        app_path (str): .app 内的主程序。
        commands (CommandPort): 执行 install_name_tool 的端口。
    """
    info = macho_info(app_path)
    if info is None:
        return
    existing = set(info.rpaths)
    if "@executable_path/../Frameworks" in existing:
        return
    tool = shutil.which("install_name_tool")
    if not tool:
        raise ConfigError(
            "install_name_tool not found; required to set the app rpath")
    commands.run([tool, "-add_rpath", "@executable_path/../Frameworks",
                  app_path])
