# -*- coding: utf-8 -*-
"""ci_tool/host 的单元测试。"""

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

from cxx_tools.ci import host
from tests.support.ci.fakes import FakeWindowsHost
from tests.support.ci.host_checks import (DecodeOutputChecks,
                                        PlatformFacadeChecks, StdioChecks)


class TestHost(PlatformFacadeChecks, DecodeOutputChecks, StdioChecks,
               unittest.TestCase):
    """平台层两条分支的共用断言 + ci 侧特有行为。"""

    host_module = host

    def test_exe_suffix_matches_platform(self):
        with FakeWindowsHost(host, True):
            self.assertEqual(host.exe_suffix(), ".exe")
        with FakeWindowsHost(host, False):
            self.assertEqual(host.exe_suffix(), "")

    def test_default_jobs_positive_and_falls_back_to_four(self):
        self.assertGreaterEqual(host.default_jobs(), 1)
        with mock.patch("os.cpu_count", return_value=None):
            self.assertEqual(host.default_jobs(), 4)

    def test_is_executable_windows_ignores_posix_bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.txt"
            path.write_bytes(b"")
            os.chmod(str(path), 0o644)
            with FakeWindowsHost(host, True):
                self.assertTrue(host.is_executable(str(path)))

    def test_default_qmake_windows_probes_candidates(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWhich, FakeWindowsHost
        with FakeWindowsHost(host, True), mock.patch(
                "shutil.which", side_effect=FakeWhich("qmake-qt5")):
            self.assertEqual(host.default_qmake(), "qmake-qt5")
        with FakeWindowsHost(host, True), mock.patch(
                "shutil.which", side_effect=FakeWhich("qmake")):
            self.assertEqual(host.default_qmake(), "qmake")
        with FakeWindowsHost(host, True), mock.patch(
                "shutil.which", return_value=None):
            self.assertEqual(host.default_qmake(), "qmake6")

    def test_merge_env_posix_keeps_exact_case(self):
        with FakeWindowsHost(host, False):
            merged = host.merge_env({"PATH": "old"}, {"Path": "new"})
        self.assertEqual(merged, {"PATH": "old", "Path": "new"})

    def test_merge_env_windows_overrides_existing_key_case_insensitively(self):
        with FakeWindowsHost(host, True):
            merged = host.merge_env(
                {"PATH": "old", "HOME": "h"}, {"Path": "new"})
        self.assertEqual(merged, {"PATH": "new", "HOME": "h"})

    def test_merge_env_windows_adds_new_keys_and_keeps_base(self):
        with FakeWindowsHost(host, True):
            merged = host.merge_env(
                {"PATH": "old"}, {"QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(merged["PATH"], "old")
        self.assertEqual(merged["QT_QPA_PLATFORM"], "offscreen")

    def test_preferred_encoding_is_non_empty(self):
        self.assertTrue(host.preferred_encoding())

    def test_preferred_encoding_falls_back_to_utf8(self):
        from unittest import mock
        with mock.patch("locale.getpreferredencoding", return_value=""):
            self.assertEqual(host.preferred_encoding(), "utf-8")


if __name__ == "__main__":
    unittest.main()
