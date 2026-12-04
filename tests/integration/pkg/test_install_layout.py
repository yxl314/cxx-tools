# -*- coding: utf-8 -*-
"""安装布局复合流程集成测试：bin/lib 布局、额外文件与多格式产物。"""

import os
import shutil
import tarfile
import tempfile
import unittest


from tests.support.pkg.binaries import (default_install_dir, executable_name,
                                    write_binary)
from tests.support.pkg.fake_command import use_fake_toolchain, write_deb_effect
from tests.support.pkg.platform import posix_only
from tests.support.pkg.fs import ensure_parent, toml_quote, write_text
from tests.support.pkg.fake_host import use_linux_host

from cxx_tools.pkg import Config, Packager
from cxx_tools.common import host


class TestInstallLayout(unittest.TestCase):
    """可执行文件在 bin/、库在 lib/、额外文件在 etc/ 的布局。"""

    def setUp(self):
        use_linux_host(self)
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-layout-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        source = os.path.join(self.tmp, "project")
        os.makedirs(source)
        write_text(os.path.join(source, "CMakeLists.txt"), "")
        self.data = os.path.join(self.tmp, "data")
        ensure_parent(os.path.join(self.data, "app.conf"))
        write_text(os.path.join(self.data, "app.conf"), "config\n")

    def _layout_effect(self):
        """安装副产物：bin/app（+lib），平台决定的 staging 布局。"""
        def effect(call):
            root = call.env.get("DESTDIR")
            if not root:
                raise AssertionError("install command has no DESTDIR")
            if host.is_windows():
                base = root
                app_name = executable_name("app")
            else:
                base = os.path.join(root, "opt", "demo")
                app_name = "app"
            app = os.path.join(base, "bin", app_name)
            lib = os.path.join(base, "lib", "libdemo.so")
            write_binary(app)
            write_binary(lib)
        return effect

    def _config(self, formats):
        """写一份多格式配置并加载。"""
        install_dir = default_install_dir()
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        formats_line = "[%s]" % ", ".join('"%s"' % item for item in formats)
        path = write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'system= "cmake"\ninstall= true\nsource= "project"\ntarget= "app"\n\n'
            '[package]\nformats= %s\n%s'
            'files= [%s]\n'
            % (formats_line, install_line,
               toml_quote(self.data + ":etc/app.conf")))
        return Config(path)

    @posix_only("平台不适用: 只有 POSIX 支持 .run 与 install_dir 布局")
    def test_bin_lib_layout_reaches_tar_and_run(self):
        """tar.gz 保留 bin/lib/etc 布局，.run 可执行。"""
        self.chain.runner.expect(
            lambda call: ("--install" in call.command and
                          os.path.basename(call.command[0]).lower().startswith(
                              "cmake")),
            effect=self._layout_effect())
        outputs = Packager(self._config(["tar.gz", "run"]), quiet=True, commands=self.chain.runner).run()
        self.assertEqual(2, len(outputs))
        with tarfile.open(outputs[0], "r:gz") as archive:
            names = archive.getnames()
        self.assertIn("opt/demo/bin/app", names)
        self.assertIn("opt/demo/lib/libdemo.so", names)
        self.assertIn("etc/app.conf", names)
        self.assertTrue(os.access(outputs[1], os.X_OK))

    def test_tar_gz_keeps_extra_files(self):
        """tar.gz 流程保留额外文件（两种平台都可打包）。"""
        self.chain.runner.expect(
            lambda call: ("--install" in call.command and
                          os.path.basename(call.command[0]).lower().startswith(
                              "cmake")),
            effect=self._layout_effect())
        outputs = Packager(self._config(["tar.gz"]), quiet=True, commands=self.chain.runner).run()
        self.assertEqual(1, len(outputs))
        with tarfile.open(outputs[0], "r:gz") as archive:
            names = archive.getnames()
        self.assertIn("etc/app.conf", names)
        app = ("bin/" + executable_name("app") if host.is_windows()
               else "opt/demo/bin/app")
        self.assertIn(app, names)

    @posix_only("平台不适用: Windows 按设计拒绝 deb")
    def test_deb_format_flow_produces_package(self):
        """请求 deb 时调用假 dpkg-deb 并产出 deb 文件。"""
        self.chain.runner.expect(
            lambda call: ("--install" in call.command and
                          os.path.basename(call.command[0]).lower().startswith(
                              "cmake")),
            effect=self._layout_effect())
        self.chain.runner.expect(
            lambda call: any(os.path.basename(item) == "dpkg-deb"
                             for item in call.command),
            effect=write_deb_effect())
        outputs = Packager(self._config(["deb"]), quiet=True, commands=self.chain.runner).run()
        self.assertEqual(1, len(outputs))
        self.assertTrue(outputs[0].endswith(".deb"))
        self.assertTrue(os.path.isfile(outputs[0]))


if __name__ == "__main__":
    unittest.main()
