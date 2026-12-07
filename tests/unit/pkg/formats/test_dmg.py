# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.dmg`` 的单元测试：hdiutil 调用与命名。"""

import os
import unittest
from unittest import mock


from tests.support.pkg.formats_case import FormatTestCase
from tests.support.pkg.fake_command import FakeCommandRunner
from tests.support.pkg.fs import write_text

from cxx_tools.common.errors import ConfigError
from cxx_tools.pkg import PackError
from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.dmg import write_dmg


def _hdiutil_suffix_effect(call, returncode=0):
    """模拟真机 hdiutil：输出名不以 .dmg 结尾时自己追加 .dmg。

    Args:
        call (FakeCall): 被记录的命令调用。
        returncode (int): 期望的模拟返回码（由 runner 登记，这里不用）。

    Returns:
        None: 副作用直接写文件。
    """
    path = call.command[-1]
    actual = path if path.endswith(".dmg") else path + ".dmg"
    write_text(actual, "dmg-image")


class TestDmg(FormatTestCase):
    """write_dmg 的产物契约。"""

    prefix = "cxx-pkg-dmg-"

    def _context(self):
        """构造打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.tmp, self.out,
                              "/opt/demo", ("x86_64", "x86_64", "x86_64"),
                              commands=FakeCommandRunner())

    def test_write_dmg_invokes_hdiutil_with_stage(self):
        """hdiutil 从整个 staging 生成 UDZO 镜像，包名用 tar 架构槽位。"""
        ctx = self._context()
        # hdiutil 的替身把镜像写到命令给出的临时路径（writer 之后会原子
        # 替换成最终产物）。
        ctx.commands.expect(
            lambda call: True,
            effect=lambda call: write_text(call.command[-1], "dmg-image"))
        with mock.patch("shutil.which", return_value="/usr/bin/hdiutil"):
            output = write_dmg(ctx)
        self.assertEqual("demo-1.0.0-x86_64.dmg",
                         os.path.basename(output))
        command = ctx.commands.commands()[0]
        self.assertEqual(command[0], "/usr/bin/hdiutil")
        self.assertIn("-srcfolder", command)
        self.assertEqual(command[command.index("-srcfolder") + 1],
                         self.stage)
        # writer 先写同目录临时文件、成功后原子替换：hdiutil 的输出参数是
        # 临时路径，最终产物仍是返回的包路径。
        temporary = command[-1]
        self.assertEqual(self.out, os.path.dirname(temporary))
        self.assertTrue(os.path.basename(temporary).startswith(
            "." + os.path.basename(output) + "."))

    def test_write_dmg_temporary_output_has_dmg_suffix(self):
        """R3P-1：hdiutil 输出名必须以 .dmg 结尾，否则它会自己追加 .dmg。"""
        ctx = self._context()
        ctx.commands.expect(
            lambda call: True,
            effect=lambda call: write_text(call.command[-1], "dmg-image"))
        with mock.patch("shutil.which", return_value="/usr/bin/hdiutil"):
            output = write_dmg(ctx)
        temporary = ctx.commands.commands()[0][-1]
        self.assertTrue(temporary.endswith(".dmg"), temporary)
        self.assertNotEqual(output, temporary)
        self.assertTrue(os.path.isfile(output))

    def test_write_dmg_succeeds_when_hdiutil_appends_dmg_suffix(self):
        """R3P-1：复现真机 hdiutil 的追加后缀行为，打包仍成功、无孤儿。"""
        ctx = self._context()
        ctx.commands.expect(
            lambda call: True, effect=_hdiutil_suffix_effect)
        with mock.patch("shutil.which", return_value="/usr/bin/hdiutil"):
            output = write_dmg(ctx)
        self.assertEqual(os.path.join(self.out, "demo-1.0.0-x86_64.dmg"),
                         output)
        self.assertTrue(os.path.isfile(output))
        # 临时文件已被 os.replace 消费，out_dir 里只剩最终产物。
        self.assertEqual(["demo-1.0.0-x86_64.dmg"], os.listdir(self.out))

    def test_write_dmg_failure_removes_produced_image(self):
        """R3P-1：hdiutil 失败时不留 .tmp.dmg 孤儿，也不动已有旧产物。"""
        ctx = self._context()
        ctx.commands.expect(
            lambda call: True, returncode=1,
            effect=_hdiutil_suffix_effect)
        with mock.patch("shutil.which", return_value="/usr/bin/hdiutil"):
            with self.assertRaises(PackError):
                write_dmg(ctx)
        self.assertEqual([], os.listdir(self.out))

    def test_write_dmg_failure_removes_appended_suffix_orphan(self):
        """R3P-1：即使工具仍按旧行为追加 .dmg，失败也不留孤儿文件。"""
        def effect(call):
            write_text(call.command[-1] + ".dmg", "orphan")
        ctx = self._context()
        ctx.commands.expect(lambda call: True, returncode=1, effect=effect)
        with mock.patch("shutil.which", return_value="/usr/bin/hdiutil"):
            with self.assertRaises(PackError):
                write_dmg(ctx)
        self.assertEqual([], os.listdir(self.out))

    def test_write_dmg_failure_keeps_previous_artifact(self):
        """R3P-1：失败运行不覆盖上一次成功生成的 dmg。"""
        ctx = self._context()
        previous = os.path.join(self.out, "demo-1.0.0-x86_64.dmg")
        write_text(previous, "previous-run")
        ctx.commands.expect(
            lambda call: True, returncode=1,
            effect=_hdiutil_suffix_effect)
        with mock.patch("shutil.which", return_value="/usr/bin/hdiutil"):
            with self.assertRaises(PackError):
                write_dmg(ctx)
        self.assertEqual(["demo-1.0.0-x86_64.dmg"], os.listdir(self.out))
        with open(previous, encoding="utf-8") as stream:
            self.assertEqual("previous-run", stream.read())

    def test_write_dmg_without_hdiutil_raises(self):
        """没有 hdiutil 时是配置错误，不是打包失败。"""
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(ConfigError):
                write_dmg(self._context())


if __name__ == "__main__":
    unittest.main()
