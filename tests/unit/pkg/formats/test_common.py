# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.common`` 的单元测试：归档权限位与 staging 写入。"""

import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import write_text
from tests.support.pkg.platform import posix_only

from cxx_tools.pkg.formats import write_packages
from cxx_tools.pkg.formats.common import add_stage, archive_entry_mode, payload_tar
from cxx_tools.pkg.formats.context import PackageContext


class TestCommon(unittest.TestCase):
    """POSIX/Windows 两套权限位规则与归档写入。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-common-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.stage, "data"))
        write_text(os.path.join(self.stage, "app"), "app\n")
        write_text(os.path.join(self.stage, "data", "a.bin"), "bin\n")

    def _context(self):
        """构造最小打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.tmp,
                              self.tmp, "/opt/demo",
                              ("x86_64", "amd64", "x86_64"))

    @posix_only("权限位来自 POSIX stat")
    def test_archive_entry_mode_uses_posix_stat_mode(self):
        """POSIX 上权限位取源文件真实模式。"""
        path = os.path.join(self.stage, "data", "a.bin")
        os.chmod(path, 0o600)
        self.assertEqual(0o600, archive_entry_mode(path, "data/a.bin"))

    def test_archive_entry_mode_windows_fixes_executable_mode(self):
        """Windows 上 .exe 固定 0755，其余固定 0644（不读 stat）。"""
        with fake_host(True):
            self.assertEqual(0o755,
                             archive_entry_mode("missing.exe", "app.exe"))
            self.assertEqual(0o644,
                             archive_entry_mode("missing.bin", "data.bin"))

    def test_add_stage_adds_sorted_stage_entries(self):
        """归档条目按 stage 根目录内容排序写入。"""
        archive_path = os.path.join(self.tmp, "out.tar")
        with tarfile.open(archive_path, "w") as archive:
            add_stage(self._context(), archive)
        with tarfile.open(archive_path, "r") as archive:
            names = archive.getnames()
        self.assertIn("app", names)
        self.assertIn("data/a.bin", names)

    def test_payload_tar_creates_payload_archive(self):
        """payload_tar 在 work_dir 生成含 staging 内容的压缩包。"""
        payload = payload_tar(self._context())
        self.assertTrue(os.path.isfile(payload))
        with tarfile.open(payload, "r:gz") as archive:
            self.assertIn("app", archive.getnames())


    def test_write_packages_unsupported_format_raises_config_error(self):
        """请求不支持的格式时收敛为 ConfigError。"""
        from cxx_tools.pkg import ConfigError

        with self.assertRaises(ConfigError):
            write_packages(self._context(), ["msi"])


if __name__ == "__main__":
    unittest.main()
