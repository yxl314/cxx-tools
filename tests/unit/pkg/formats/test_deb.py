# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.deb`` 的单元测试：control 生成与 dpkg-deb 调用。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fake_command import (any_tool, use_fake_toolchain,
                                        write_deb_effect)
from tests.support.pkg.fs import write_text

from cxx_tools.pkg import ConfigError
from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.deb import write_deb


class TestDeb(unittest.TestCase):
    """deb 产物与 control 文件（对外 Deb822 契约）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-deb-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.stage, "opt", "demo"))
        write_text(os.path.join(self.stage, "opt", "demo", "app"), "app\n")
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)
        self.out = os.path.join(self.tmp, "dist")
        os.makedirs(self.out)
        self.chain = use_fake_toolchain(self, self.tmp)

    def _context(self, description="", depends="", maintainer="unknown"):
        """构造打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.work,
                              self.out, "/opt/demo",
                              ("x86_64", "amd64", "x86_64"),
                              depends=depends, description=description,
                              maintainer=maintainer)

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，用于模拟工具缺失。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    def test_write_deb_creates_package_and_control(self):
        """调用 dpkg-deb 产出包，control 含公开元数据字段。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        output = write_deb(self._context())
        self.assertTrue(os.path.isfile(output))
        control = os.path.join(self.work, "debroot", "DEBIAN", "control")
        with open(control, "r", encoding="utf-8") as stream:
            text = stream.read()
        self.assertIn("Package: demo", text)
        self.assertIn("Version: 1.0.0", text)
        self.assertIn("Architecture: amd64", text)
        self.assertIn("Maintainer: unknown", text)

    def test_write_deb_rejects_newline_in_single_line_fields(self):
        """maintainer/depends 含换行时报配置错误，不生成可注入的 control。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        for kwargs in ({"maintainer": "a\nB: injected"},
                       {"depends": "libc6\nX: y"}):
            context = self._context(**kwargs)
            with self.assertRaises(ConfigError):
                write_deb(context)

    def test_write_deb_rejects_invalid_package_name(self):
        """包名不符合 Debian 规则时报配置错误。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        context = self._context()
        context.name = "My App"
        with self.assertRaises(ConfigError):
            write_deb(context)

    def test_write_deb_rejects_invalid_version(self):
        """版本不以数字开头/含空格时报配置错误。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        for version in ("1.0 beta", "v1.0.0", ""):
            context = self._context()
            context.version = version
            with self.assertRaises(ConfigError):
                write_deb(context)

    def test_write_deb_accepts_policy_conforming_name_and_version(self):
        """合法的包名（小写/数字/+.-）与版本通过校验。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        context = self._context()
        context.name = "my-app2+git"
        context.version = "1.0.0-1+deb12u1"
        output = write_deb(context)
        self.assertTrue(os.path.isfile(output))

    def test_validate_metadata_accepts_epoch_version(self):
        """带 epoch 的 Debian 版本（2:1.0）通过校验。"""
        deb_module = __import__("cxx_tools.pkg.formats.deb", fromlist=["x"])
        self.assertIsNone(deb_module.validate_metadata(
            "my-app2+git", "2:1.0.0-1+deb12u1"))

    def test_control_file_uses_lf_newlines(self):
        """control 是 LF 行尾的 Deb822 文本，不受宿主平台行尾影响。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        write_deb(self._context(description="line1\nline2"))
        control = os.path.join(self.work, "debroot", "DEBIAN", "control")
        with open(control, "rb") as stream:
            data = stream.read()
        self.assertNotIn(b"\r", data)
        self.assertTrue(data.endswith(b"\n"))
        self.assertIn(b"Description: line1\n line2\n", data)

    def test_write_deb_includes_depends_field(self):
        """配置了 depends 时写入 Depends 字段。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        write_deb(self._context(depends="libc6, libstdc++6"))
        control = os.path.join(self.work, "debroot", "DEBIAN", "control")
        with open(control, "r", encoding="utf-8") as stream:
            self.assertIn("Depends: libc6, libstdc++6", stream.read())

    def test_write_deb_continues_multiline_description(self):
        """多行描述按 Deb822 续行规则写成以空格开头的行。"""
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        write_deb(self._context(description="first line\nsecond line"))
        control = os.path.join(self.work, "debroot", "DEBIAN", "control")
        with open(control, "r", encoding="utf-8") as stream:
            lines = stream.read().splitlines()
        self.assertIn("Description: first line", lines)
        self.assertIn(" second line", lines)

    def test_write_deb_missing_tool_raises_config_error(self):
        """缺 dpkg-deb 时报配置错误。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("dpkg-deb")
        with self.assertRaises(ConfigError):
            write_deb(self._context())


    def test_write_deb_without_fakeroot_calls_dpkg_directly(self):
        """机器没有 fakeroot 时直接调用 dpkg-deb 并产出包文件。"""
        self._restrict_path_to_fake_bin()
        self.chain.runner.expect(any_tool("dpkg-deb"),
                                 effect=write_deb_effect())
        output = write_deb(self._context())
        self.assertTrue(os.path.isfile(output))


if __name__ == "__main__":
    unittest.main()
