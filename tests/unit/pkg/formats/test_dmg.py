# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.dmg`` 的单元测试：hdiutil 调用与命名。"""

import os
import unittest
from unittest import mock


from tests.support.pkg.formats_case import FormatTestCase
from tests.support.pkg.fake_command import FakeCommandRunner

from cxx_tools.common.errors import ConfigError
from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.dmg import write_dmg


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
        with mock.patch("shutil.which", return_value="/usr/bin/hdiutil"):
            output = write_dmg(ctx)
        self.assertEqual("demo-1.0.0-x86_64.dmg",
                         os.path.basename(output))
        command = ctx.commands.commands()[0]
        self.assertEqual(command[0], "/usr/bin/hdiutil")
        self.assertIn("-srcfolder", command)
        self.assertEqual(command[command.index("-srcfolder") + 1],
                         self.stage)
        self.assertEqual(command[-1], output)

    def test_write_dmg_without_hdiutil_raises(self):
        """没有 hdiutil 时是配置错误，不是打包失败。"""
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(ConfigError):
                write_dmg(self._context())


if __name__ == "__main__":
    unittest.main()
