# -*- coding: utf-8 -*-
"""Qt 部署复合流程集成测试：假 Qt 树 + 假 readelf/ldd/patchelf。

流程：预编译入口链接 Qt → 依赖收集（替身）→ 插件/翻译部署 → qt.conf →
归档。真实 Qt 工具链验证由 tests/probes 的最小探针承担。
"""

import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.elf import write_elf
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.platform import posix_only
from tests.support.pkg.fs import toml_quote, write_text

from cxx_tools.pkg import Config, Packager


class TestQtDeploy(unittest.TestCase):
    """POSIX Qt 运行时部署进入包内布局。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-qt-flow-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.binary = write_elf(os.path.join(self.tmp, "prebuilt"))
        self.qt = os.path.join(self.tmp, "qt")
        self.platforms = os.path.join(self.qt, "plugins", "platforms")
        os.makedirs(self.platforms)
        write_text(os.path.join(self.platforms, "libqoffscreen.so"), "plugin")
        self.translations = os.path.join(self.qt, "translations")
        os.makedirs(self.translations)
        write_text(os.path.join(self.translations, "qt_zh.qm"), "qm")
        self.qt_lib = os.path.join(self.tmp, "qtlib")
        os.makedirs(self.qt_lib)
        self.lib = write_elf(os.path.join(self.qt_lib, "libQt5Core.so.5"))

    def _config(self):
        """写一份带 Qt 的预编译配置并加载。"""
        path = write_text(
            os.path.join(self.tmp, "cxx_tools.pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= "tar.gz"\n'
            'install_dir= "/opt/demo"\n\n[qt]\nprefix= %s\nplugins= %s\n'
            'translations= %s\n' % (
                toml_quote(self.binary), toml_quote(self.qt),
                toml_quote(os.path.join(self.qt, "plugins")),
                toml_quote(self.translations)))
        return Config(path)

    def _fake_qt_links(self):
        """替身返回 "入口链接 Qt5Core"，并把 soname 映射到真实 ELF 文件。"""
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: "
            "[libQt5Core.so.5]\n")
        self.chain.runner.ldd_output = (
            "\tlibQt5Core.so.5 => %s (0x00007f00)\n" % self.lib)

    @posix_only("平台不适用: Windows 用 windeployqt 与自包含布局，无 POSIX 插件复制")
    def test_qt_runtime_is_deployed_into_package(self):
        """包内含 Qt 库、平台插件、翻译与 qt.conf。"""
        self._fake_qt_links()
        outputs = Packager(self._config(), formats=["tar.gz"],
                           quiet=True).run()
        with tarfile.open(outputs[0], "r:gz") as archive:
            names = archive.getnames()
        self.assertIn("opt/demo/lib/libQt5Core.so.5", names)
        self.assertIn("opt/demo/plugins/platforms/libqoffscreen.so", names)
        self.assertIn("opt/demo/translations/qt_zh.qm", names)
        self.assertIn("opt/demo/qt.conf", names)


if __name__ == "__main__":
    unittest.main()
