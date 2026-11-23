# -*- coding: utf-8 -*-
"""CLI 打包流程集成测试：假外部工具，真实产品对象与文件系统。

流程：命令行入口 → 配置 → 构建（假 cmake）→ staging → tar.gz → 校验和。
"""

import contextlib
import io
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

from tests.support.pkg.binaries import default_install_dir, executable_name
from tests.support.pkg.fake_command import use_fake_toolchain, write_install_effect
from tests.support.pkg.fs import toml_quote, write_text

from cxx_tools.common import host
from cxx_tools.pkg.cli import main


class TestCliPackaging(unittest.TestCase):
    """命令行完整打包流程与退出码。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-flow-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        source = os.path.join(self.tmp, "project")
        os.makedirs(source)
        write_text(os.path.join(source, "CMakeLists.txt"), "")
        install_dir = default_install_dir()
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        self.config = write_text(
            os.path.join(self.tmp, "cxx_tools.pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'system= "cmake"\nsource= "project"\ntarget= "demo"\n\n'
            '[package]\nformats= "tar.gz"\n%s' % install_line)

    def _expect_install(self):
        """假 cmake install 把可执行文件装进 staging。"""
        self.chain.runner.expect(
            lambda call: ("install" in call.command and
                          os.path.basename(call.command[0]).lower().startswith(
                              "cmake")),
            effect=write_install_effect(default_install_dir(), "demo"))

    def test_cli_build_and_package_flow_returns_zero(self):
        """构建 → 打包流程退出 0，产出 tar.gz 与校验和。"""
        self._expect_install()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = main(["--config", self.config, "--quiet"])
        self.assertEqual(0, status)
        dist = os.path.join(self.tmp, "dist")
        packages = [name for name in os.listdir(dist)
                    if name.endswith(".tar.gz")]
        self.assertEqual(1, len(packages))
        member = (executable_name("demo") if host.is_windows()
                  else "opt/demo/demo")
        with tarfile.open(os.path.join(dist, packages[0]), "r:gz") as archive:
            self.assertIn(member, archive.getnames())
        self.assertTrue(os.path.isfile(os.path.join(dist, "SHA256SUMS")))

    def test_cli_checksums_disabled_flow(self):
        """checksums = false 的流程不产校验和文件。"""
        self._expect_install()
        config = write_text(
            os.path.join(self.tmp, "no-sums.toml"),
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\ntarget= "demo"\n\n[package]\nformats= "tar.gz"\n'
            "%schecksums = false\n" % (
                'install_dir= %s\n' % toml_quote(default_install_dir())
                if default_install_dir() else ""))
        with contextlib.redirect_stdout(io.StringIO()):
            status = main(["--config", config, "--quiet"])
        self.assertEqual(0, status)
        self.assertFalse(os.path.isfile(
            os.path.join(self.tmp, "dist", "SHA256SUMS")))


if __name__ == "__main__":
    unittest.main()
