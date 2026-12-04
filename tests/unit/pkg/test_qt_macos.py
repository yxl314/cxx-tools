# -*- coding: utf-8 -*-
"""macOS Qt 部署命令构造与配置错误。"""

import os
import sys
import tempfile
import unittest
from unittest import mock

from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.macho import write_macho
from tests.support.pkg.fs import write_text
from cxx_tools.pkg import Config
from cxx_tools.common.errors import ConfigError
from cxx_tools.pkg.deps.macos import bundle_root
from cxx_tools.pkg.qt.macos import (deploy_macos_qt,
                                    qt_major_from_macho)


class FakeCommands(object):
    """记录 macdeployqt 调用。"""

    def __init__(self):
        self.calls = []

    def run(self, command, cwd=None, env=None, check=True):
        self.calls.append(list(command))
        return 0, ""


class TestMacOSQt(unittest.TestCase):
    """macdeployqt 只在真实 .app bundle 上运行。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.app = os.path.join(
            self.root, "Demo.app", "Contents", "MacOS", "Demo")
        os.makedirs(os.path.dirname(self.app))
        write_macho(self.app, ["@rpath/QtCore.framework/Versions/A/QtCore"])
        self.config_path = write_text(
            os.path.join(self.root, "cxx_pkg.toml"),
            '[project]\nname="demo"\n[qt]\nmacdeployqt="%s"\n'
            % sys.executable.replace("\\", "/"))

    def _config(self):
        return Config(self.config_path)

    def test_detects_qt_framework_and_bundle(self):
        self.assertEqual(qt_major_from_macho(self.app), 6)
        self.assertTrue(bundle_root(self.app).endswith("Demo.app"))

    def test_deploy_runs_macdeployqt_on_bundle(self):
        commands = FakeCommands()
        with fake_host(False, macos=True), mock.patch(
                "cxx_tools.pkg.qt.macos.shutil.which",
                return_value="/fake/install_name_tool"):
            ran = deploy_macos_qt(self._config(), self.app,
                                  commands=commands)
        self.assertTrue(ran)
        self.assertGreaterEqual(len(commands.calls), 2)
        self.assertEqual(commands.calls[0][1],
                         bundle_root(self.app))
        self.assertIn("-always-overwrite", commands.calls[0])
        rpath = [call for call in commands.calls if "-add_rpath" in call]
        self.assertEqual(len(rpath), 1, commands.calls)
        self.assertIn("@executable_path/../Frameworks", rpath[0])

    def test_non_bundle_qt_binary_is_config_error(self):
        plain = os.path.join(self.root, "plain")
        write_macho(plain, ["@rpath/QtCore.framework/Versions/A/QtCore"])
        with fake_host(False, macos=True):
            with self.assertRaises(ConfigError):
                deploy_macos_qt(self._config(), plain, commands=FakeCommands())

    def test_qt_disabled_skips(self):
        cfg = Config(write_text(
            os.path.join(self.root, "disabled.toml"),
            '[project]\nname="demo"\n[qt]\nenabled=false\n'))
        with fake_host(False, macos=True):
            self.assertFalse(deploy_macos_qt(cfg, self.app,
                                             commands=FakeCommands()))


if __name__ == "__main__":
    unittest.main()
