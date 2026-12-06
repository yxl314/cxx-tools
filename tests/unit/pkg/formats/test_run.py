# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.run`` 的单元测试：自解压脚本结构。"""

import io
import os
import tarfile
import unittest


from tests.support.pkg.formats_case import FormatTestCase
from tests.support.pkg.fake_command import FakeCommandRunner

from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.run import write_run

class TestRun(FormatTestCase):
    """write_run 生成的脚本头与载荷。"""

    prefix = "cxx-pkg-run-"

    def _context(self):
        """构造打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.tmp, self.out,
                              "/opt/demo", ("x86_64", "amd64", "x86_64"),
                              commands=FakeCommandRunner())

    def test_write_run_creates_executable_installer(self):
        """生成的文件可执行且以 shell 头开始。"""
        output = write_run(self._context())
        self.assertTrue(os.access(output, os.X_OK))
        with open(output, "rb") as stream:
            header = stream.read(512)
        self.assertTrue(header.startswith(b"#!/bin/sh\n"))
        self.assertIn(b"DESTDIR", header)

    def test_write_run_embeds_payload_marker(self):
        """脚本头与 tar 载荷之间有分隔标记，安装脚本据此定位载荷。"""
        output = write_run(self._context())
        with open(output, "rb") as stream:
            content = stream.read()
        self.assertIn(b"__CXX_PKG_PAYLOAD__\n", content)
        self.assertGreater(len(content), len(b"__CXX_PKG_PAYLOAD__\n"))

    def test_write_run_name_uses_tar_arch_slot(self):
        """包名使用 arch 元组的 tar 槽位。"""
        output = write_run(self._context())
        self.assertEqual("demo-1.0.0-x86_64.run",
                         os.path.basename(output))

    def test_write_run_payload_owner_is_root(self):
        """.run 的安装 payload 记录 root:root（0:0），不带构建用户属主。"""
        output = write_run(self._context())
        with open(output, "rb") as stream:
            content = stream.read()
        payload = content.split(b"__CXX_PKG_PAYLOAD__\n", 1)[1]
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            members = archive.getmembers()
        self.assertTrue(members)
        for member in members:
            self.assertEqual(0, member.uid, member.name)
            self.assertEqual(0, member.gid, member.name)
            self.assertEqual("root", member.uname, member.name)
            self.assertEqual("root", member.gname, member.name)

if __name__ == "__main__":
    unittest.main()
