# -*- coding: utf-8 -*-
"""standardize_tool/host 的单元测试。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.standardize import host
from tests.support.ci.fakes import FakeWindowsHost
from tests.support.ci.host_checks import (DecodeOutputChecks,
                                        PlatformFacadeChecks, StdioChecks)


class TestHost(PlatformFacadeChecks, DecodeOutputChecks, StdioChecks,
               unittest.TestCase):
    """平台层两条分支的共用断言 + standardize 侧文件模式。"""

    host_module = host

    def test_set_file_mode_windows_ignores_chmod_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_bytes(b"x")
            with FakeWindowsHost(host, True), mock.patch(
                    "os.chmod", side_effect=OSError("not supported")):
                host.set_file_mode(str(target), 0o644)

    def test_set_file_mode_posix_reports_chmod_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_bytes(b"x")
            with FakeWindowsHost(host, False), mock.patch(
                    "os.chmod", side_effect=OSError("denied")):
                with self.assertRaises(OSError):
                    host.set_file_mode(str(target), 0o644)

    def test_default_qmake_windows_probes_candidates(self):
        from tests.support.ci.fakes import FakeWhich
        with FakeWindowsHost(host, True), mock.patch(
                "shutil.which", side_effect=FakeWhich("qmake-qt5")):
            self.assertEqual(host.default_qmake(), "qmake-qt5")
        with FakeWindowsHost(host, True), mock.patch(
                "shutil.which", return_value=None):
            self.assertEqual(host.default_qmake(), "qmake6")

    def test_preferred_encoding_is_non_empty(self):
        self.assertTrue(host.preferred_encoding())

    def test_preferred_encoding_falls_back_to_utf8(self):
        with mock.patch("locale.getpreferredencoding", return_value=""):
            self.assertEqual(host.preferred_encoding(), "utf-8")


if __name__ == "__main__":
    unittest.main()
