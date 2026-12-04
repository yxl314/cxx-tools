# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.qt.deployer`` 的单元测试：Qt 运行时部署契约。"""

import os
import shutil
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

    def _stage(self):
        """创建 staging 目录并返回路径。"""
        stage = os.path.join(self.tmp, "stage")
        os.makedirs(stage)
        return stage

    def _platform_plugin_root(self, *names):
        """建一个含指定平台插件的 Qt 插件根目录。

        Args:
            *names (str): ``platforms/`` 下的插件文件名。

        Returns:
            str: 插件根目录。
        """
        plugin_root = os.path.join(self.tmp, "qtplugins")
        platform_dir = os.path.join(plugin_root, "platforms")
        os.makedirs(platform_dir)
        for name in names:
            write_text(os.path.join(platform_dir, name), "plugin")
        return plugin_root

    def _plugin_config(self, prefix, extra=""):
        """写指向 prefix 的 [qt] 配置（plugins 固定为 <prefix>/plugins）。

        Args:
            prefix (str): Qt 安装前缀。
            extra (str): 追加在 [qt] 段内的字段文本。

        Returns:
            Config: 已加载的配置。
        """
        return self._config('[qt]\nprefix= %s\nplugins= %s\n%s' % (
            toml_quote(prefix), toml_quote(os.path.join(prefix, "plugins")),
            extra))

    def _posix_app(self):
        """创建 POSIX 应用目录与占位主程序。

        Returns:
            tuple[str, str]: ``(app_dir, app)``。
        """
        app_dir = self._app_dir()
        app = os.path.join(app_dir, "app")
        write_text(app, "placeholder")
        return app_dir, app

    def _posix_deployer(self, config, app_dir, app,
                        needed=("libQt5Core.so.5",), collector=None):
        """构造 POSIX 场景的 QtDeployer（插件目录 <app_dir>/plugins）。

        Args:
            config (Config): 项目配置。
            app_dir (str): 应用安装目录。
            app (str): 已安装的主程序路径。
            needed (tuple[str, ...]): 已收集的动态库 soname。
            collector: 依赖收集器替身；None 时用 StubCollector。

        Returns:
            QtDeployer: 部署器。
        """
        return QtDeployer(
            config, set(needed), app_dir, os.path.join(app_dir, "plugins"),
            collector if collector is not None else StubCollector(), app, commands=self.chain.runner)

    def _windows_app(self, imports):
        """创建 Windows 应用目录与 PE 主程序。

        Args:
            imports (list[str]): PE 导入表里的 DLL 名。

        Returns:
            tuple[str, str]: ``(app_dir, app)``。
        """
        app_dir = self._app_dir()
        app = write_pe(os.path.join(app_dir, "app.exe"), imports)
        return app_dir, app

    def _windows_deployer(self, config, app_dir, app):
        """构造 Windows 场景的 QtDeployer（不需要依赖收集器）。"""
        return QtDeployer(config, set(), app_dir,
                          os.path.join(app_dir, "plugins"), None, app, commands=self.chain.runner)

    def _windows_fixture(self, imports, create_plugin, gui, prefix=None):
        """准备 Windows 应用：Qt 安装树、假 windeployqt、配置与 PE 主程序。

        Args:
            imports (list[str]): PE 导入表里的 DLL 名。
            create_plugin (bool): 假 windeployqt 是否写 qwindows.dll。
            gui (bool): 假 windeployqt 是否写 Qt GUI 依赖。
            prefix (str): 复用已有的 Qt 安装树；None 时新建。

        Returns:
            tuple: ``(config, app_dir, app)``。
        """
        windeployqt = self._expect_windeployqt(create_plugin=create_plugin,
                                              gui=gui)
        prefix = prefix or self._qt_tree()
        config = self._config('[qt]\nprefix= %s\nwindeployqt= %s\n' % (
            toml_quote(prefix), toml_quote(windeployqt)))
        app_dir, app = self._windows_app(imports)
        return config, app_dir, app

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
        plugin_root = self._platform_plugin_root(
            "qwindows.dll", "qoffscreen.dll", "qminimal.dll", "qdirect2d.dll")
        stage = self._stage()
        copied = supplement_platform_plugins(plugin_root, stage)
        self.assertEqual(["qoffscreen.dll", "qminimal.dll"], copied)
        self.assertEqual([], supplement_platform_plugins(plugin_root, stage))

    def test_supplement_platform_plugins_honours_custom_names(self):
        """显式名单只复制实际存在的插件。"""
        plugin_root = self._platform_plugin_root("qwindows.dll")
        stage = self._stage()
        self.assertEqual(
            ["qwindows.dll"],
            supplement_platform_plugins(plugin_root, stage,
                                        ["qwindows.dll", "missing.dll"]))

    def test_supplement_platform_plugins_empty_root_is_noop(self):
        """插件根目录为空时返回空列表。"""
        stage = self._stage()
        self.assertEqual([], supplement_platform_plugins("", stage))

    def test_deploy_posix_copies_plugins_conf_and_translations(self):
        """POSIX：复制插件/翻译并生成 qt.conf。"""
        prefix = self._qt_tree()
        config = self._plugin_config(
            prefix,
            'translations= %s\n'
            % toml_quote(os.path.join(prefix, "translations")))
        app_dir, app = self._posix_app()
        with fake_host(False):
            deployer = self._posix_deployer(config, app_dir, app)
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
        config = self._plugin_config(prefix, "platform_plugins= []\n")
        app_dir, app = self._posix_app()
        with fake_host(False):
            with self.assertRaises(ConfigError):
                self._posix_deployer(config, app_dir, app).deploy()

    def test_qt_conf_uses_lf_and_forward_slashes(self):
        """qt.conf 统一 LF 行尾，Prefix 用 / 分隔（Windows 也如此）。"""
        prefix = self._qt_tree()
        config = self._plugin_config(prefix)
        app_dir, app = self._posix_app()
        with fake_host(False):
            self.assertTrue(self._posix_deployer(config, app_dir, app).deploy())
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
                              os.path.join(app_dir, "plugins"), None, "", commands=self.chain.runner)
        self.assertEqual(0, deployer.major)
        self.assertFalse(deployer.deploy())

    def test_deploy_false_values_disable_deployment(self):
        """enabled = false 时关闭部署。"""
        prefix = self._qt_tree()
        app_dir, app = self._posix_app()
        config = self._config(
            '[qt]\nprefix= %s\nenabled= false\n' % toml_quote(prefix))
        with fake_host(False):
            deployer = self._posix_deployer(config, app_dir, app)
            self.assertFalse(deployer.deploy())
        for value in ("off", "no", "0"):
            with self.assertRaises(ConfigError):
                self._config(
                    '[qt]\nprefix= %s\nenabled= "%s"\n'
                    % (toml_quote(prefix), value))

    def test_deploy_missing_qt_plugins_raises_config_error(self):
        """检测到 Qt 但找不到插件根目录是配置错误。"""
        app_dir, app = self._posix_app()
        with fake_host(False):
            with self.assertRaises(ConfigError):
                self._posix_deployer(self._config(), app_dir, app).deploy()

    def test_deploy_platform_plugin_dependency_error_raises(self):
        """必需平台插件（qxcb）依赖无法解析时报 PackError。"""
        prefix = self._qt_tree(platforms=("libqxcb.so",))
        config = self._plugin_config(prefix)
        app_dir, app = self._posix_app()
        collector = StubCollector(fail_on=["libqxcb"])
        with fake_host(False):
            with self.assertRaises(PackError):
                self._posix_deployer(config, app_dir, app,
                                     collector=collector).deploy()

    def test_deploy_windows_runs_windeployqt(self):
        """Windows：windeployqt 部署 GUI 运行时并补齐平台插件。"""
        qt_prefix = self._qt_tree()
        share_plugins = os.path.join(qt_prefix, "share", "qt6", "plugins",
                                     "platforms")
        os.makedirs(share_plugins)
        for name in ("qoffscreen.dll", "qminimal.dll"):
            write_text(os.path.join(share_plugins, name), "plugin")
        config, app_dir, app = self._windows_fixture(
            ["Qt6Gui.dll", "Qt6Core.dll"], create_plugin=True, gui=True,
            prefix=qt_prefix)
        with fake_host(True):
            self.assertTrue(
                self._windows_deployer(config, app_dir, app).deploy())
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "platforms", "qwindows.dll")))
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "platforms", "qoffscreen.dll")))

    def test_deploy_windows_console_program_needs_no_plugins(self):
        """只链接 QtCore 的控制台程序没有平台插件也不报错。"""
        config, app_dir, app = self._windows_fixture(
            ["Qt6Core.dll"], create_plugin=False, gui=False)
        with fake_host(True):
            self.assertTrue(
                self._windows_deployer(config, app_dir, app).deploy())

    def test_deploy_windows_missing_platform_plugin_raises(self):
        """GUI 程序部署后没有 qwindows.dll 时报 PackError。"""
        config, app_dir, app = self._windows_fixture(
            ["Qt6Gui.dll", "Qt6Core.dll"], create_plugin=False, gui=True)
        with fake_host(True):
            with self.assertRaises(PackError):
                self._windows_deployer(config, app_dir, app).deploy()

    def test_deploy_missing_windeployqt_raises_config_error(self):
        """Windows 上找不到 windeployqt 是配置错误。"""
        app_dir, app = self._windows_app(["Qt6Gui.dll", "Qt6Core.dll"])
        config = self._config(
            '[qt]\nwindeployqt= %s\n'
            % toml_quote(os.path.join(
                self.tmp, "missing", "windeployqt.exe")))
        with fake_host(True):
            with self.assertRaises(ConfigError):
                self._windows_deployer(config, app_dir, app).deploy()

    def test_deploy_windows_detects_qt_major_from_pe(self):
        """Windows 上从 PE 导入表识别 Qt 主版本。"""
        app_dir, app = self._windows_app(
            ["Qt6Core.dll", "Qt6Widgets.dll", "KERNEL32.dll"])
        with fake_host(True):
            deployer = self._windows_deployer(self._config(), app_dir, app)
        self.assertEqual(6, deployer.major)


    def test_supplement_platform_plugins_ignores_blank_names(self):
        """名单里的空串被跳过，其余插件照常补齐。"""
        plugin_root = self._platform_plugin_root("qwindows.dll")
        stage = self._stage()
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
        config = self._plugin_config(prefix)
        app_dir, app = self._posix_app()
        needed = ("libQt5Core.so.5", "libQt5Sql.so.5")
        with fake_host(False):
            deployer = self._posix_deployer(config, app_dir, app,
                                            needed=needed)
            self.assertTrue(deployer.deploy())
        self.assertTrue(os.path.isfile(os.path.join(
            app_dir, "plugins", "sqldrivers", "libqsqlite.so")))


if __name__ == "__main__":
    unittest.main()
