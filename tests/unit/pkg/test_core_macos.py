# -*- coding: utf-8 -*-
"""macOS 打包分支的单元测试：Mach-O 依赖复制与归档。"""

import os
import shutil
import tarfile
import tempfile
import unittest

from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.macho import MH_DYLIB, write_macho
from tests.support.pkg.fs import write_text
from tests.support.pkg.binaries import default_install_dir
from cxx_tools.pkg import Config, ConfigError, Packager
from cxx_tools.pkg.formats import MACOS_FORMATS


class TestMacOSPackaging(unittest.TestCase):
    """在模拟的 macOS 宿主上走 complete 打包流程。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-macos-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.host = fake_host(False, macos=True)
        self.host.__enter__()
        self.addCleanup(self.host.__exit__, None, None, None)
        self.binary = os.path.join(self.tmp, "demo")
        self.lib = os.path.join(self.tmp, "libfoo.dylib")
        write_macho(self.binary, ["@rpath/libfoo.dylib"],
                    ["@executable_path/."])
        write_macho(self.lib, filetype=MH_DYLIB)
        self.chain = use_fake_toolchain(
            self, self.tmp, tools=("install_name_tool",))

    def _config(self, formats='["tar.gz"]'):
        return Config(write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\nlib_dirs= ["."]\n\n'
            '[package]\nformats= %s\ninstall_dir= %s\n'
            % (repr(self.binary), formats,
               '"%s"' % default_install_dir())))

    def test_package_bundles_macho_library(self):
        """macOS 分支复制 dylib，并用 tar.gz 归档 staging。"""
        packager = Packager(self._config(), quiet=True,
                            commands=self.chain.runner)
        created = packager.run()
        self.assertEqual(1, len(created))
        with tarfile.open(created[0], "r:gz") as archive:
            names = archive.getnames()
        self.assertIn("opt/demo/demo", names)
        self.assertIn("opt/demo/lib/libfoo.dylib", names)
        self.assertTrue(any(
            "install_name_tool" in " ".join(call)
            for call in self.chain.runner.commands()))

    def test_linux_formats_are_rejected_on_macos(self):
        """deb/rpm/run 不在 macOS 格式集合里，构造期报配置错误。"""
        with self.assertRaises(ConfigError):
            Packager(self._config('["deb"]'), quiet=True,
                     commands=self.chain.runner)
        self.assertIn("tar.gz", MACOS_FORMATS)


if __name__ == "__main__":
    unittest.main()
