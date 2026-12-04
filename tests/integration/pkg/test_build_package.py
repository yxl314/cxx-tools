# -*- coding: utf-8 -*-
"""构建 → 打包复合流程集成测试（假 cmake，真实 Packager 与归档）。"""

import os
import shutil
import tarfile
import tempfile
import unittest


from tests.support.pkg.binaries import default_install_dir, executable_name
from tests.support.pkg.fake_command import use_fake_toolchain, write_install_effect
from tests.support.pkg.fs import toml_quote, write_text
from tests.support.pkg.platform import posix_only
from tests.support.pkg.fake_host import use_linux_host

from cxx_tools.pkg import Config, Packager
from cxx_tools.common import host


class TestBuildPackage(unittest.TestCase):
    """CMake 构建到 tar.gz 的数据流。"""

    def setUp(self):
        use_linux_host(self)
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-build-package-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        source = os.path.join(self.tmp, "project")
        os.makedirs(source)
        write_text(os.path.join(source, "CMakeLists.txt"), "")

    def _config(self):
        """写一份 CMake 构建模式配置并加载。"""
        install_dir = default_install_dir()
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        path = write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'system= "cmake"\ninstall= true\nsource= "project"\ntarget= "demo"\n\n'
            '[package]\nformats= ["tar.gz"]\n%s' % install_line)
        return Config(path)

    def _expect_install(self, dynamic=True):
        """登记安装副作用；dynamic=False 写出静态链接产物。"""
        self.chain.runner.expect(
            lambda call: ("--install" in call.command and
                          os.path.basename(call.command[0]).lower().startswith(
                              "cmake")),
            effect=write_install_effect(default_install_dir(), "demo",
                                        dynamic=dynamic))

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，模拟工具确实缺失的环境。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    def test_build_flow_packages_installed_payload(self):
        """安装到 staging 的产物进入归档，工作目录被清理。"""
        self._expect_install()
        outputs = Packager(self._config(),
                           quiet=True, commands=self.chain.runner).run()
        self.assertEqual(1, len(outputs))
        member = (executable_name("demo") if host.is_windows()
                  else "opt/demo/demo")
        with tarfile.open(outputs[0], "r:gz") as archive:
            self.assertIn(member, archive.getnames())
        dist = os.path.join(self.tmp, "dist")
        self.assertEqual([], [name for name in os.listdir(dist)
                              if os.path.isdir(os.path.join(dist, name))])

    @posix_only("Windows 用 PE，没有 readelf/ldd/patchelf 动态链接工具")
    def test_static_build_does_not_require_dynamic_link_tools(self):
        """构建产物是静态链接时，缺 ldd/patchelf 也能完成打包。"""
        self._expect_install(dynamic=False)
        self._restrict_path_to_fake_bin()
        for name in ("ldd", "patchelf"):
            self.chain.bin.remove(name)
        outputs = Packager(self._config(),
                           quiet=True, commands=self.chain.runner).run()
        self.assertEqual(1, len(outputs))
        self.assertTrue(os.path.isfile(outputs[0]))
        dynamic_tools = [
            command for command in self.chain.runner.commands()
            if os.path.basename(command[0]) in ("ldd", "patchelf")]
        self.assertEqual([], dynamic_tools)

    def test_build_flow_passes_install_prefix_to_cmake(self):
        """安装前缀通过 cmake --install --prefix 传入（外部 argv 契约）。"""
        self._expect_install()
        Packager(self._config(), quiet=True, commands=self.chain.runner).run()
        install = self.chain.runner.command_with("--install")
        expected_prefix = "/" if host.is_windows() else "/opt/demo"
        self.assertEqual(expected_prefix,
                         install[install.index("--prefix") + 1])
        configure = [command for command in self.chain.runner.commands()
                     if "-S" in command][0]
        self.assertNotIn("-DCMAKE_INSTALL_PREFIX=", " ".join(configure))
        self.assertIn("-DCMAKE_BUILD_TYPE=Release", configure)


if __name__ == "__main__":
    unittest.main()
