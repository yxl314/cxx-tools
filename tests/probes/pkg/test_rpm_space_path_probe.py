# -*- coding: utf-8 -*-
"""R3P-3 真机探针：``%files`` 里含空格的安装路径可被真实 rpmbuild 打包。

仅在装有 rpmbuild/rpm 的 Linux 上运行；其它平台/缺工具时跳过。验证方式不是
检查 spec 文本，而是真的构建出 rpm 再用 ``rpm -qpl`` 读回载荷，确保引号写法
被 rpm 接受且包内路径与 tar.gz/deb 一致。
"""

import os
import platform
import shutil
import subprocess
import tempfile
import unittest

from tests.support.pkg.fs import ensure_parent, write_text
from tests.support.pkg.platform import linux_only

from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.rpm import write_rpm
from cxx_tools.pkg.support.run import CommandPort


def _rpm_arch():
    """返回本机 rpm 架构名（rpmbuild 的 BuildArch/RPMS 子目录）。

    Returns:
        str: rpm 架构名。
    """
    machine = platform.machine().lower()
    return {"amd64": "x86_64", "x86_64": "x86_64",
            "arm64": "aarch64", "aarch64": "aarch64"}.get(machine, machine)


@linux_only("rpmbuild/rpm 是 Linux 打包工具")
@unittest.skipUnless(shutil.which("rpmbuild") and shutil.which("rpm"),
                     "rpmbuild/rpm not installed")
class TestRpmSpacePathProbe(unittest.TestCase):
    """真实 rpmbuild 下的空格路径载荷。"""

    def setUp(self):
        """创建独立工作目录。"""
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-rpm-space-probe-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_space_path_is_packaged(self):
        """含空格的 package.dirs 目标能被 rpmbuild 接受并出现在包载荷里。"""
        stage = os.path.join(self.tmp, "stage")
        app = os.path.join(stage, "opt", "spacepath", "app")
        ensure_parent(app)
        write_text(app, "app\n")
        payload = os.path.join(stage, "share", "dir with space", "f.txt")
        ensure_parent(payload)
        write_text(payload, "payload\n")
        work = os.path.join(self.tmp, "work")
        out = os.path.join(self.tmp, "dist")
        os.makedirs(work)
        os.makedirs(out)
        arch = _rpm_arch()
        ctx = PackageContext(
            "spacepath", "1.0.0", stage, work, out, "/opt/spacepath",
            ("x86_64", "amd64", arch),
            extra_paths=["/share/dir with space"],
            commands=CommandPort())
        output = write_rpm(ctx)
        self.assertTrue(os.path.isfile(output))
        listing = subprocess.run(["rpm", "-qpl", output],
                                 capture_output=True, text=True)
        self.assertEqual(0, listing.returncode, listing.stderr)
        self.assertIn("/share/dir with space/f.txt", listing.stdout)
        self.assertIn("/opt/spacepath", listing.stdout)


if __name__ == "__main__":
    unittest.main()
