# -*- coding: utf-8 -*-
"""安装策略复合流程集成测试：``install = false / auto`` 对包内容的影响。"""

import os
import shutil
import tarfile
import tempfile
import unittest


from tests.support.pkg.binaries import default_install_dir, executable_name
from tests.support.pkg.fake_command import (tool, use_fake_toolchain,
                                        write_build_effect,
                                        write_install_effect)
from tests.support.pkg.fs import ensure_parent, toml_quote, write_text
from tests.support.pkg.fake_host import use_linux_host

from cxx_tools.pkg import Config, PackError, Packager
from cxx_tools.common import host


class TestInstallModes(unittest.TestCase):
    """install 开关与 auto 探测决定"包里装什么"。"""

    def setUp(self):
        use_linux_host(self)
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-install-modes-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        source = os.path.join(self.tmp, "project")
        os.makedirs(source)
        write_text(os.path.join(source, "CMakeLists.txt"), "")

    def _config(self, install_line):
        """写一份带指定 install 策略的配置并加载。"""
        install_dir = default_install_dir()
        install_dir_line = ('install_dir= %s\n' % toml_quote(install_dir)
                            if install_dir else "")
        path = write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'system= "cmake"\nsource= "project"\ntarget= "app"\n'
            '%s\n[package]\nformats= ["tar.gz"]\n%s'
            % (install_line, install_dir_line))
        return Config(path)

    def _write_build_files(self, text):
        """在构建目录写 build.ninja，供 install=auto 探测。"""
        build_dir = os.path.join(self.tmp, "build")
        if not os.path.isdir(build_dir):
            os.makedirs(build_dir)
        write_text(os.path.join(build_dir, "build.ninja"), text)

    def _expect_build_output(self):
        """登记 configure 在构建目录产出可执行文件的副作用。"""
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "-S" in call.command),
            effect=write_build_effect(os.path.join(self.tmp, "build"), "app"))

    def _members(self, output):
        """返回 tar.gz 成员名列表。"""
        with tarfile.open(output, "r:gz") as archive:
            return archive.getnames()

    def _app_member(self):
        """返回包内可执行文件的成员名。"""
        if host.is_windows():
            return executable_name("app")
        return "opt/demo/app"

    def test_install_false_packages_build_output_only(self):
        """install = false：包内只有构建产物，不调用安装命令。"""
        self._expect_build_output()
        outputs = Packager(self._config('install= false\n'),
                           quiet=True, commands=self.chain.runner).run()
        self.assertEqual(1, len(outputs))
        self.assertIn(self._app_member(), self._members(outputs[0]))
        self.assertFalse([call for call in self.chain.calls()
                          if "--install" in call.command])

    def test_auto_without_install_target_packages_build_output(self):
        """install = auto 且没有 install 目标：跳过安装，直接收构建产物。"""
        self._write_build_files("build all: phony app\n")
        self._expect_build_output()
        outputs = Packager(self._config('install= "auto"\n'),
                           quiet=True, commands=self.chain.runner).run()
        self.assertIn(self._app_member(), self._members(outputs[0]))
        self.assertFalse([call for call in self.chain.calls()
                          if "--install" in call.command])

    def test_auto_with_install_target_installs_with_prefix_override(self):
        """install = auto 且有 install 目标：用 --install --prefix 覆盖前缀。"""
        self._write_build_files(
            "build install: phony CMakeFiles/install.util\n")
        self._expect_build_output()
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "--install" in call.command),
            effect=write_install_effect(default_install_dir(), "app"))
        outputs = Packager(self._config('install= "auto"\n'),
                           quiet=True, commands=self.chain.runner).run()
        self.assertIn(self._app_member(), self._members(outputs[0]))
        install_calls = [call for call in self.chain.calls()
                         if "--install" in call.command]
        self.assertEqual(1, len(install_calls))
        self.assertIn("--prefix", install_calls[0].command)

    def test_auto_without_app_warns_and_uses_build_output(self):
        """install = auto 但安装规则没装主程序：告警并回退构建产物。"""
        self._write_build_files("build install: phony x\n")
        self._expect_build_output()

        def install_effect(call):
            relative = os.path.join(call.env["DESTDIR"], "share", "data.txt")
            ensure_parent(relative)
            write_text(relative, "data\n")

        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "--install" in call.command),
            effect=install_effect)
        outputs = Packager(self._config('install= "auto"\n'),
                           quiet=True, commands=self.chain.runner).run()
        self.assertIn(self._app_member(), self._members(outputs[0]))
        self.assertTrue(any("install = false" in message
                            for message in self.chain.warnings))

    def test_install_true_without_app_raises(self):
        """install = true 但安装规则没装主程序：打包失败，不回退。"""
        self._expect_build_output()

        def install_effect(call):
            relative = os.path.join(call.env["DESTDIR"], "share", "data.txt")
            ensure_parent(relative)
            write_text(relative, "data\n")

        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "--install" in call.command),
            effect=install_effect)
        with self.assertRaises(PackError):
            Packager(self._config("install= true\n"), quiet=True, commands=self.chain.runner).run()


if __name__ == "__main__":
    unittest.main()
