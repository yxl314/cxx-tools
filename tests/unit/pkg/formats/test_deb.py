# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.deb`` 的单元测试：control 生成与 dpkg-deb 调用。"""

import os
import unittest

from tests.support.pkg.fake_command import (any_tool,
                                        write_deb_effect)
from tests.support.pkg.fs import write_text
from tests.support.pkg.platform import posix_only, requires_symlinks

from tests.support.pkg.formats_case import FormatTestCase

from cxx_tools.pkg import ConfigError
from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.deb import write_deb

class TestDeb(FormatTestCase):
    """deb 产物与 control 文件（对外 Deb822 契约）。"""

    prefix = "cxx-pkg-deb-"
    with_work = True
    with_chain = True

    def _context(self, description="", depends="", maintainer="unknown"):
        """构造打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.work,
                              self.out, "/opt/demo",
                              ("x86_64", "amd64", "x86_64"),
                              depends=depends, description=description,
                              maintainer=maintainer, commands=self.chain.runner)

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

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_write_deb_preserves_versioned_library_symlinks(self):
        """P-K5：deb 重拷 staging 时保留版本化共享库的符号链接链。

        旧实现走 ``copy_file`` 的"目标在目标位置已存在才保留相对链接"策略，
        结果取决于 ``os.listdir`` 顺序：链接被解引用成多份同内容实体，deb
        与 tar/zip/rpm 内容不一致。
        """
        library = os.path.join(self.stage, "lib")
        os.makedirs(library)
        write_text(os.path.join(library, "libcorelib.so.1.2.3"), "payload")
        os.symlink("libcorelib.so.1.2.3",
                   os.path.join(library, "libcorelib.so.1"))
        os.symlink("libcorelib.so.1",
                   os.path.join(library, "libcorelib.so"))
        seen = {}

        def effect(call):
            """检查 dpkg-deb 构建根，再写出假 deb。"""
            root = call.command[-2]
            target = os.path.join(root, "lib")
            seen["entries"] = sorted(os.listdir(target))
            seen["link1"] = os.path.islink(
                os.path.join(target, "libcorelib.so.1"))
            seen["target1"] = os.readlink(
                os.path.join(target, "libcorelib.so.1"))
            write_deb_effect()(call)

        self.chain.runner.expect(any_tool("dpkg-deb"), effect=effect)
        output = write_deb(self._context())
        self.assertTrue(os.path.isfile(output))
        self.assertEqual(3, len(seen["entries"]))
        self.assertTrue(seen["link1"])
        self.assertEqual("libcorelib.so.1.2.3", seen["target1"])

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

    def test_write_deb_does_not_merge_staged_debian_into_control(self):
        """P9：staging 顶层 DEBIAN/ 不并入 deb 控制区。

        否则 ``package.files = ["hook:DEBIAN/postinst"]`` 之类的载荷会把
        maintainer script 塞进 dpkg 控制区（安装期以 root 执行）。控制区只由
        本工具生成，载荷里的同名目录既不进控制区也不当普通文件。
        """
        staged = os.path.join(self.stage, "DEBIAN")
        os.makedirs(staged)
        write_text(os.path.join(staged, "postinst"),
                   "#!/bin/sh\nexit 0\n")
        write_text(os.path.join(self.stage, "payload.txt"), "payload")
        self.chain.runner.expect(
            any_tool("dpkg-deb"),
            effect=write_deb_effect())
        write_deb(self._context())
        control_dir = os.path.join(self.work, "debroot", "DEBIAN")
        self.assertEqual(["control"], sorted(os.listdir(control_dir)))
        self.assertTrue(os.path.isfile(
            os.path.join(self.work, "debroot", "payload.txt")))

    def test_write_deb_missing_tool_raises_config_error(self):
        """缺 dpkg-deb 时报配置错误。"""
        self.restrict_path_to_fake_bin()
        self.chain.bin.remove("dpkg-deb")
        with self.assertRaises(ConfigError):
            write_deb(self._context())

    def test_write_deb_without_fakeroot_uses_root_owner_group(self):
        """机器没有 fakeroot 时用 dpkg-deb --root-owner-group 固定归属。"""
        self.restrict_path_to_fake_bin()
        self.chain.runner.expect(any_tool("dpkg-deb"),
                                 effect=write_deb_effect())
        output = write_deb(self._context())
        self.assertTrue(os.path.isfile(output))
        calls = self.chain.runner.commands()
        self.assertTrue(any("--root-owner-group" in call for call in calls))

if __name__ == "__main__":
    unittest.main()
