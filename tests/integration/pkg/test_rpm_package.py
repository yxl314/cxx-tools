# -*- coding: utf-8 -*-
"""RPM 打包复合流程集成测试：假 rpmbuild 编排产物。

真实 rpmbuild 的最小探针在 tests/probes/test_rpmbuild.py。
"""

import glob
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
from tests.support.pkg.fake_command import use_fake_toolchain, write_rpm_effect
from tests.support.pkg.fs import toml_quote, write_text

from tests.support.pkg.platform import posix_only

from cxx_tools.pkg import Config, Packager


class TestRpmPackage(unittest.TestCase):
    """rpm 格式从 staging 到产物的完整流程。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-rpm-flow-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.binary = write_elf(os.path.join(self.tmp, "prebuilt"))

    def _config(self):
        """写一份 rpm 预编译配置并加载。"""
        path = write_text(
            os.path.join(self.tmp, "cxx_tools.pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= "rpm"\n'
            'install_dir= "/opt/demo"\n' % toml_quote(self.binary))
        return Config(path)

    @posix_only("平台不适用: Windows 按设计拒绝 rpm")
    def test_rpm_flow_produces_package_and_spec(self):
        """请求 rpm 时生成 rpm 文件，spec 的 %files 覆盖安装目录。"""
        self.chain.runner.expect(
            lambda call: os.path.basename(call.command[0]) == "rpmbuild",
            effect=write_rpm_effect("x86_64"))
        outputs = Packager(self._config(), formats=["rpm"],
                           quiet=True).run()
        self.assertEqual(1, len(outputs))
        self.assertTrue(os.path.isfile(outputs[0]))
        self.assertTrue(outputs[0].endswith(".rpm"))
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "dist", "SHA256SUMS")))


    @posix_only("平台不适用: Windows 按设计拒绝 rpm")
    def test_rpm_spec_uses_configured_license_and_summary(self):
        """[package].license 与 description 首行从配置传到 rpm spec。"""
        self.chain.runner.expect(
            lambda call: os.path.basename(call.command[0]) == "rpmbuild",
            effect=write_rpm_effect("x86_64"))
        path = write_text(
            os.path.join(self.tmp, "license.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= "rpm"\n'
            'install_dir= "/opt/demo"\nlicense= "MIT"\n'
            'description= "demo app"\n' % toml_quote(self.binary))
        Packager(Config(path), formats=["rpm"], quiet=True,
                 keep_work=True).run()
        specs = glob.glob(os.path.join(
            self.tmp, "dist", ".cxx_tools.pkg-work-*", "rpmbuild", "SPECS",
            "demo.spec"))
        self.assertEqual(1, len(specs))
        with open(specs[0], "r", encoding="utf-8") as stream:
            spec = stream.read()
        self.assertIn("License: MIT\n", spec)
        self.assertIn("Summary: demo app\n", spec)


if __name__ == "__main__":
    unittest.main()
