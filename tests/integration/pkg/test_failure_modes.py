# -*- coding: utf-8 -*-
"""失败路径复合流程集成测试：外部工具失败与配置边界。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.elf import write_elf
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fs import toml_quote, write_text

from tests.support.pkg.platform import posix_only

from cxx_tools.pkg import Config, ConfigError, Packager, PackError


class TestFailureModes(unittest.TestCase):
    """失败时不能静默产出残缺包。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-failure-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.binary = write_elf(os.path.join(self.tmp, "prebuilt"))
        self.source = os.path.join(self.tmp, "project")
        os.makedirs(self.source)
        write_text(os.path.join(self.source, "CMakeLists.txt"), "")

    def _prebuilt_config(self, extra=""):
        """最小预编译配置。"""
        path = write_text(
            os.path.join(self.tmp, "cxx_tools.pkg.toml"),
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= "tar.gz"\n'
            'install_dir= "/opt/demo"\n%s'
            % (toml_quote(self.binary), extra))
        return Config(path)

    def _build_config(self):
        """最小 CMake 构建配置。"""
        path = write_text(
            os.path.join(self.tmp, "build.toml"),
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\ntarget= "demo"\n\n[package]\n'
            'formats= "tar.gz"\ninstall_dir= "/opt/demo"\n')
        return Config(path)

    @posix_only("平台不适用: Windows 用 PE，没有 patchelf/RPATH 重写")
    def test_patchelf_failure_aborts_packaging(self):
        """patchelf 失败必须中止打包，不能静默成功。"""
        self.chain.runner.expect(
            lambda call: ("install" in call.command and
                          os.path.basename(call.command[0]) == "cmake"),
            effect=lambda call: write_elf(
                os.path.join(call.env["DESTDIR"], "opt", "demo", "demo")))
        self.chain.runner.expect(
            lambda call: "patchelf" in os.path.basename(call.command[0]),
            returncode=7)
        with self.assertRaises(PackError):
            Packager(self._build_config(), formats=["tar.gz"],
                     quiet=True).run()
        dist = os.path.join(self.tmp, "dist")
        self.assertEqual([], [name for name in os.listdir(dist)
                              if name.endswith(".tar.gz")])

    def test_ambiguous_build_system_fails_before_dist(self):
        """构建系统不明确是配置错误，且在创建 dist 前失败。"""
        write_text(os.path.join(self.tmp, "CMakeLists.txt"), "")
        write_text(os.path.join(self.tmp, "app.pro"), "")
        config = Config(write_text(
            os.path.join(self.tmp, "ambiguous.toml"),
            '[project]\nname= "demo"\n\n[build]\nsystem= "auto"\n\n'
            '[package]\nformats= "tar.gz"\n'))
        with self.assertRaises(ConfigError):
            Packager(config).run()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_extra_destination_escape_fails_before_dist(self):
        """额外文件目标逃出 staging 是配置错误，预检与运行结论一致。"""
        data = os.path.join(self.tmp, "data")
        os.makedirs(data)
        write_text(os.path.join(data, "payload.txt"), "payload\n")
        config = self._prebuilt_config(
            'files= %s\n' % toml_quote(data + ":../outside"))
        with self.assertRaises(ConfigError):
            Packager(config, quiet=True).check_config()
        with self.assertRaises(ConfigError):
            Packager(config, quiet=True).run()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_non_elf_prebuilt_binary_is_config_error(self):
        """预编译入口不是 ELF 时按配置错误报出。"""
        path = write_text(os.path.join(self.tmp, "script"), "#!/bin/sh\n")
        config = Config(write_text(
            os.path.join(self.tmp, "non-elf.toml"),
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= "tar.gz"\n'
            'install_dir= "/opt/demo"\n' % toml_quote(path)))
        with self.assertRaises(ConfigError):
            Packager(config, quiet=True).run()


if __name__ == "__main__":
    unittest.main()
