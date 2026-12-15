# -*- coding: utf-8 -*-
"""``tests.support.audit.project.temp_dir`` 的清理重试语义。

Windows 上 Defender/索引器会瞬时独占测试刚写出的文件（例如 tidy 的
``clang-tidy-db/*.tmp``），``TemporaryDirectory.cleanup`` 抛 ``WinError 32``
时用例会随机变红。``temp_dir`` 对瞬时错误做有限重试，重试仍失败时用
``ignore_errors`` 收尾，不能把清理失败抛给用例。
"""

import shutil
import unittest
from unittest import mock

from tests.support.audit import project as project_support


class TestTempDirCleanup(unittest.TestCase):
    """临时目录清理：瞬时占用重试、持续占用降级忽略。"""

    def setUp(self):
        # 重试间隔在测试里置零，避免为了验证重试而真的等待。
        self._delay = mock.patch.object(
            project_support, "_CLEANUP_DELAY_SEC", 0.0)
        self._delay.start()
        self.addCleanup(self._delay.stop)

    def test_transient_cleanup_error_is_retried(self):
        real_rmtree = shutil.rmtree
        calls = []

        def flaky_rmtree(path, *args, **kwargs):
            """第一次清理抛 WinError 32 等价错误，之后正常删除。"""
            calls.append(path)
            if len(calls) == 1:
                raise OSError(32, "The process cannot access the file")
            return real_rmtree(path, *args, **kwargs)

        with mock.patch.object(
                project_support.shutil, "rmtree", side_effect=flaky_rmtree):
            with project_support.temp_dir() as path:
                (path / "leftover.tmp").write_text("x", encoding="utf-8")
        self.assertEqual(len(calls), 2)
        self.assertFalse(path.exists())

    def test_persistent_cleanup_error_is_ignored_after_retries(self):
        calls = []

        def always_locked(path, *args, **kwargs):
            """始终模拟被占用；ignore_errors 的降级调用也必须走到。"""
            calls.append(kwargs.get("ignore_errors", False))
            if kwargs.get("ignore_errors"):
                # 真实 rmtree(ignore_errors=True) 不抛异常，只是尽力删除。
                return None
            raise OSError(32, "The process cannot access the file")

        with mock.patch.object(
                project_support.shutil, "rmtree", side_effect=always_locked):
            with project_support.temp_dir() as path:
                (path / "leftover.tmp").write_text("x", encoding="utf-8")
        # 前几次重试不带 ignore_errors，最后一次降级为 ignore_errors=True。
        self.assertEqual(
            calls, [False] * project_support._CLEANUP_ATTEMPTS + [True])
        # 降级语义：残留目录不再由用例清理（环境瞬时占用，交给系统清理）。
        shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
