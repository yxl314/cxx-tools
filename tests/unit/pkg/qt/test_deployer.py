# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.qt.deployer`` 的单元测试：Qt 运行时部署契约。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest


from tests.support.pkg.fake_collector import StubCollector
from tests.support.pkg.fake_command import use_fake_toolchain, write_windeployqt_effect
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import toml_quote, write_text
from tests.support.pkg.pe import write_pe

from cxx_tools.pkg import Config, ConfigError, PackError
from cxx_tools.pkg.qt.deployer import (QtDeployer, supplement_platform_plugins,
                                 windeployqt_command)


class TestDeployer(unittest.TestCase):
    """Qt 部署命令构造、插件补齐与平台分叉行为。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-qt-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp,
                                        tools=("windeployqt", "qmake"))

    def _config(self, text=""):
        """写一份配置并加载。"""
        return Config(write_text(os.path.join(self.tmp, "cxx_pkg.toml"),
                                 '[project]\nname= "demo"\n' + text))

    def _expect_windeployqt(self, create_plugin, gui):
        """准备假 windeployqt 并登记期望，返回其可执行文件路径。

        Args:
            create_plugin (bool): 是否写出 Qt 插件。
            gui (bool): 是否写 Qt GUI 依赖。

        Returns:
            str: windeployqt 假工具路径。
        """
        path = os.path.join(self.tmp, "windeployqt.exe")
        write_text(path, "placeholder\n")
        self.chain.runner.expect(
            lambda call: "windeployqt" in os.path.basename(call.command[0]),
            effect=write_windeployqt_effect(create_plugin=create_plugin,
                                           gui=gui))
        return path

    def _app_dir(self):
        """创建应用目录并返回路径。"""
        app_dir = os.path.join(self.tmp, "app")
        if not os.path.isdir(app_dir):
            os.makedirs(app_dir)
        return app_dir

    def _qt_tree(self, platforms=("libqoffscreen.so",)):
        """构造最小 Qt 安装树（plugins + translations）。"""
        prefix = os.path.join(self.tmp, "qt")
        platform_dir = os.path.join(prefix, "plugins", "platforms")
        image_dir = os.path.join(prefix, "plugins", "imageformats")
        for directory in (platform_dir, image_dir):
            if not os.path.isdir(directory):
                os.makedirs(directory)
        for name in platforms:
            write_text(os.path.join(platform_dir, name), "plugin")
        write_text(os.path.join(image_dir, "libqjpeg.so"), "plugin")
        translations = os.path.join(prefix, "translations")
        os.makedirs(translations)
        write_text(os.path.join(translations, "qt_zh.qm"), "qm")
        return prefix

    def test_windeployqt_command_default_disables_translations(self):
        """默认传 --no-translations 缩小包体（对外 argv 契约）。"""
        command = windeployqt_command(
            "windeployqt.exe", "stage", "stage/app.exe", "")
        self.assertEqual(
            ["windeployqt.exe", "--release", "--dir", "stage",
             "--no-translations", "stage/app.exe"], command)

    def test_windeployqt_command_keeps_translations_when_configured(self):
        """配置了翻译目录时不传 --no-translations。"""
        command = windeployqt_command(
            "windeployqt.exe", "stage", "stage/app.exe", "translations")
        self.assertNotIn("--no-translations", command)

    def test_supplement_platform_plugins_copies_default_plugins(self):
        """默认补齐 qoffscreen/qminimal 平台插件，已存在时不重复复制。"""
        plugin_root = os.path.join(self.tmp, "qtplugins")
        platform_dir = os.path.join(plugin_root, "platforms")
        os.makedirs(platform_dir)
        for name in ("qwindows.dll", "qoffscreen.dll", "qminimal.dll",
                     "qdirect2d.dll"):
            write_text(os.path.join(platform_dir, name), "plugin")
        stage = os.path.join(self.tmp, "stage")
        os.makedirs(stage)
        copied = supplement_platform_plugins(plugin_root, stage)
        self.assertEqual(["qoffscreen.dll", "qminimal.dll"], copied)
        self.assertEqual([], supplement_platform_plugins(plugin_root, stage))

    def test_supplement_platform_plugins_honours_custom_names(self):
        """显式名单只复制实际存在的插件。"""
        plugin_root = os.path.join(self.tmp, "qtplugins")
        platform_dir = os.path.join(plugin_root, "platforms")
        os.makedirs(platform_dir)
        write_text(os.path.join(platform_dir, "qwindows.dll"), "plugin")
        stage = os.path.join(self.tmp, "stage")
        os.makedirs(stage)
        self.assertEqual(
            ["qwindows.dll"],
            supplement_platform_plugins(plugin_root, stage,
                                        ["qwindows.dll", "missing.dll"]))

    def test_supplement_platform_plugins_empty_root_is_noop(self):
        """插件根目录为空时返回空列表。"""
        stage = os.path.join(self.tmp, "stage")
        os.makedirs(stage)
        self.assertEqual([], supplement_platform_plugins("", stage))

    def test_deploy_posix_copies_plugins_conf_and_translations(self):
        """POSIX：复制插件/翻译并生成 qt.conf。"""
        prefix = self._qt_tree()
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        config = self._config(
            '[qt]\nprefix= %s\nplugins= %s\ntranslations= %s\n' % (
                toml_quote(prefix),
                toml_quote(os.path.join(prefix, "plugins")),
                toml_quote(os.path.join(prefix, "translations"))))
        with fake_host(False):
            deployer = QtDeployer(config, {"libQt5Core.so.5"}, app_dir,
                                  os.path.join(app_dir, "plugins"),
                                  StubCollector(), app)
            self.assertEqual(5, deployer.major)
            self.assertTrue(deployer.deploy())
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "plugins", "platforms", "libqoffscreen.so")))
        self.assertTrue(os.path.isfile(os.path.join(app_dir, "qt.conf")))
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "translations", "qt_zh.qm")))

    def test_deploy_posix_empty_platform_plugins_deploys_none(self):
        """显式 platform_plugins=[] 表示不部署平台插件，而不是复制全部。"""
        prefix = self._qt_tree(platforms=("libqxcb.so", "libqoffscreen.so"))
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        config = self._config(
            '[qt]\nprefix= %s\nplugins= %s\nplatform_plugins= []\n' % (
                toml_quote(prefix),
                toml_quote(os.path.join(prefix, "plugins"))))
        with fake_host(False):
            deployer = QtDeployer(config, {"libQt5Core.so.5"}, app_dir,
                                  os.path.join(app_dir, "plugins"),
                                  StubCollector(), app)
            with self.assertRaises(ConfigError):
                deployer.deploy()

    def test_qt_conf_uses_lf_and_forward_slashes(self):
        """qt.conf 统一 LF 行尾，Prefix 用 / 分隔（Windows 也如此）。"""
        prefix = self._qt_tree()
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        config = self._config(
            '[qt]\nprefix= %s\nplugins= %s\n' % (
                toml_quote(prefix),
                toml_quote(os.path.join(prefix, "plugins"))))
        with fake_host(False):
            deployer = QtDeployer(config, {"libQt5Core.so.5"}, app_dir,
                                  os.path.join(app_dir, "plugins"),
                                  StubCollector(), app)
            self.assertTrue(deployer.deploy())
        conf = os.path.join(app_dir, "qt.conf")
        with open(conf, "rb") as stream:
            data = stream.read()
        self.assertNotIn(b"\r", data)
        self.assertEqual(
            b"[Paths]\nPrefix=.\nPlugins=plugins\n"
            b"Libraries=lib\nTranslations=translations\n", data)

    def test_deploy_returns_false_without_qt(self):
        """未链接 Qt 时不做部署。"""
        app_dir = self._app_dir()
        deployer = QtDeployer(self._config(), set(), app_dir,
                              os.path.join(app_dir, "plugins"), None, "")
        self.assertEqual(0, deployer.major)
        self.assertFalse(deployer.deploy())

    def test_deploy_false_values_disable_deployment(self):
        """enabled = false 时关闭部署；旧的 "off"/"no" 写法不再是合法值。"""
        prefix = self._qt_tree()
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        config = self._config(
            '[qt]\nprefix= %s\nenabled= false\n' % toml_quote(prefix))
        with fake_host(False):
            deployer = QtDeployer(config, {"libQt5Core.so.5"}, app_dir,
                                  os.path.join(app_dir, "plugins"),
                                  StubCollector(), app)
            self.assertFalse(deployer.deploy())
        for value in ("off", "no", "0"):
            with self.assertRaises(ConfigError):
                self._config(
                    '[qt]\nprefix= %s\nenabled= "%s"\n'
                    % (toml_quote(prefix), value))

    def test_deploy_missing_qt_plugins_raises_config_error(self):
        """检测到 Qt 但找不到插件根目录是配置错误。"""
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        with fake_host(False):
            with self.assertRaises(ConfigError):
                QtDeployer(self._config(), {"libQt5Core.so.5"}, app_dir,
                           os.path.join(app_dir, "plugins"), StubCollector(),
                           app).deploy()

    def test_deploy_platform_plugin_dependency_error_raises(self):
        """必需平台插件（qxcb）依赖无法解析时报 PackError。"""
        prefix = self._qt_tree(platforms=("libqxcb.so",))
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        config = self._config(
            '[qt]\nprefix= %s\nplugins= %s\n' % (
                toml_quote(prefix),
                toml_quote(os.path.join(prefix, "plugins"))))
        collector = StubCollector(fail_on=["libqxcb"])
        with fake_host(False):
            with self.assertRaises(PackError):
                QtDeployer(config, {"libQt5Core.so.5"}, app_dir,
                           os.path.join(app_dir, "plugins"), collector,
                           app).deploy()

    def test_deploy_windows_runs_windeployqt(self):
        """Windows：windeployqt 部署 GUI 运行时并补齐平台插件。"""
        qt_prefix = self._qt_tree()
        share_plugins = os.path.join(qt_prefix, "share", "qt6", "plugins",
                                     "platforms")
        os.makedirs(share_plugins)
        for name in ("qoffscreen.dll", "qminimal.dll"):
            write_text(os.path.join(share_plugins, name), "plugin")
        app_dir = self._app_dir()
        app = write_pe(os.path.join(app_dir, "app.exe"),
                       ["Qt6Gui.dll", "Qt6Core.dll"])
        windeployqt = os.path.join(self.tmp, "windeployqt.exe")
        write_text(windeployqt, "placeholder\n")
        self.chain.runner.expect(
            lambda call: "windeployqt" in os.path.basename(call.command[0]),
            effect=write_windeployqt_effect(create_plugin=True, gui=True))
        config = self._config(
            '[qt]\nprefix= %s\nwindeployqt= %s\n' % (
                toml_quote(qt_prefix), toml_quote(windeployqt)))
        with fake_host(True):
            self.assertTrue(QtDeployer(
                config, set(), app_dir, os.path.join(app_dir, "plugins"),
                None, app).deploy())
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "platforms", "qwindows.dll")))
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "platforms", "qoffscreen.dll")))

    def test_deploy_windows_console_program_needs_no_plugins(self):
        """只链接 QtCore 的控制台程序没有平台插件也不报错。"""
        qt_prefix = self._qt_tree()
        app_dir = self._app_dir()
        app = write_pe(os.path.join(app_dir, "app.exe"), ["Qt6Core.dll"])
        windeployqt = os.path.join(self.tmp, "windeployqt.exe")
        write_text(windeployqt, "placeholder\n")
        self.chain.runner.expect(
            lambda call: "windeployqt" in os.path.basename(call.command[0]),
            effect=write_windeployqt_effect(create_plugin=False, gui=False))
        config = self._config(
            '[qt]\nprefix= %s\nwindeployqt= %s\n' % (
                toml_quote(qt_prefix), toml_quote(windeployqt)))
        with fake_host(True):
            self.assertTrue(QtDeployer(
                config, set(), app_dir, os.path.join(app_dir, "plugins"),
                None, app).deploy())

    def test_deploy_windows_missing_platform_plugin_raises(self):
        """GUI 程序部署后没有 qwindows.dll 时报 PackError。"""
        qt_prefix = self._qt_tree()
        app_dir = self._app_dir()
        app = write_pe(os.path.join(app_dir, "app.exe"),
                       ["Qt6Gui.dll", "Qt6Core.dll"])
        windeployqt = os.path.join(self.tmp, "windeployqt.exe")
        write_text(windeployqt, "placeholder\n")
        self.chain.runner.expect(
            lambda call: "windeployqt" in os.path.basename(call.command[0]),
            effect=write_windeployqt_effect(create_plugin=False, gui=True))
        config = self._config(
            '[qt]\nprefix= %s\nwindeployqt= %s\n' % (
                toml_quote(qt_prefix), toml_quote(windeployqt)))
        with fake_host(True):
            with self.assertRaises(PackError):
                QtDeployer(config, set(), app_dir,
                           os.path.join(app_dir, "plugins"), None,
                           app).deploy()

    def test_deploy_missing_windeployqt_raises_config_error(self):
        """Windows 上找不到 windeployqt 是配置错误。"""
        app_dir = self._app_dir()
        app = write_pe(os.path.join(app_dir, "app.exe"),
                       ["Qt6Gui.dll", "Qt6Core.dll"])
        config = self._config(
            '[qt]\nwindeployqt= %s\n'
            % toml_quote(os.path.join(
                self.tmp, "missing", "windeployqt.exe")))
        with fake_host(True):
            with self.assertRaises(ConfigError):
                QtDeployer(config, set(), app_dir,
                           os.path.join(app_dir, "plugins"), None,
                           app).deploy()

    def test_deploy_windows_detects_qt_major_from_pe(self):
        """Windows 上从 PE 导入表识别 Qt 主版本。"""
        app_dir = self._app_dir()
        app = write_pe(os.path.join(app_dir, "app.exe"),
                       ["Qt6Core.dll", "Qt6Widgets.dll", "KERNEL32.dll"])
        with fake_host(True):
            deployer = QtDeployer(self._config(), set(), app_dir,
                                  os.path.join(app_dir, "plugins"), None, app)
        self.assertEqual(6, deployer.major)


    def test_supplement_platform_plugins_ignores_blank_names(self):
        """名单里的空串被跳过，其余插件照常补齐。"""
        plugin_root = os.path.join(self.tmp, "qtplugins")
        platform_dir = os.path.join(plugin_root, "platforms")
        os.makedirs(platform_dir)
        write_text(os.path.join(platform_dir, "qwindows.dll"), "plugin")
        stage = os.path.join(self.tmp, "stage")
        os.makedirs(stage)
        self.assertEqual(
            ["qwindows.dll"],
            supplement_platform_plugins(plugin_root, stage,
                                        ["", "qwindows.dll"]))

    def test_deploy_posix_copies_sqldrivers_when_linked(self):
        """链接 QtSql 时同时部署 sqldrivers 插件。"""
        prefix = self._qt_tree()
        sql_dir = os.path.join(prefix, "plugins", "sqldrivers")
        os.makedirs(sql_dir)
        write_text(os.path.join(sql_dir, "libqsqlite.so"), "plugin")
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        config = self._config(
            '[qt]\nprefix= %s\nplugins= %s\n' % (
                toml_quote(prefix),
                toml_quote(os.path.join(prefix, "plugins"))))
        with fake_host(False):
            deployer = QtDeployer(config,
                                  {"libQt5Core.so.5", "libQt5Sql.so.5"},
                                  app_dir, os.path.join(app_dir, "plugins"),
                                  StubCollector(), app)
            self.assertTrue(deployer.deploy())
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "plugins", "sqldrivers", "libqsqlite.so")))


if __name__ == "__main__":
    unittest.main()
