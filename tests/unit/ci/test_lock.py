# -*- coding: utf-8 -*-
"""ci/lock 的单元测试：项目级锁的互斥、释放与错误文案。"""

from pathlib import Path
import os
import tempfile
import unittest


from cxx_tools.ci import lock
from cxx_tools.common.errors import ConfigError


class TestProjectLock(unittest.TestCase):
    """同一日志目录上的锁互斥，释放后可重新获取。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.log_dir = Path(self._tmp.name) / "ci-logs"
        self._locks = []

    def tearDown(self):
        # Windows 上仍打开的锁文件句柄会阻止临时目录删除（CRT 打开文件不带
        # FILE_SHARE_DELETE），所以必须在 cleanup 之前显式释放本次测试持有的锁。
        for held in self._locks:
            held.release()
        self._locks.clear()
        self._tmp.cleanup()

    def _acquire(self):
        """获取并登记一把锁；tearDown 统一释放。"""
        held = lock.ProjectLock(str(self.log_dir))
        self._locks.append(held)
        held.acquire()
        return held

    def test_lock_path_is_inside_log_dir(self):
        self.assertEqual(str(self.log_dir / lock.LOCK_FILE_NAME),
                         lock.lock_path_for(str(self.log_dir)))

    def test_acquire_creates_lock_file_with_pid(self):
        project_lock = self._acquire()
        path = Path(lock.lock_path_for(str(self.log_dir)))
        self.assertTrue(path.is_file())
        self.assertEqual(str(os.getpid()), path.read_text(
            encoding="utf-8").strip())

    def test_second_instance_is_rejected(self):
        self._acquire()
        second = lock.ProjectLock(str(self.log_dir))
        with self.assertRaises(lock.LockError) as caught:
            second.acquire()
        message = str(caught.exception)
        self.assertIn("already running", message)
        self.assertIn(lock.LOCK_FILE_NAME, message)
        # CLI 按配置错误处理并发冲突（退出码 2）。
        self.assertIsInstance(caught.exception, ConfigError)

    def test_release_allows_reacquire(self):
        first = lock.ProjectLock(str(self.log_dir))
        first.acquire()
        first.release()
        self._acquire()
        self.assertTrue(Path(lock.lock_path_for(str(self.log_dir))).is_file())

    def test_release_without_acquire_is_noop(self):
        lock.ProjectLock(str(self.log_dir)).release()

    def test_context_manager_releases(self):
        with lock.ProjectLock(str(self.log_dir)):
            with self.assertRaises(lock.LockError):
                lock.ProjectLock(str(self.log_dir)).acquire()
        # 退出上下文后应能重新获取。
        self._acquire()

    def test_project_lock_returns_none_without_output_dir(self):
        self.assertIsNone(lock.project_lock({}))
        self.assertIsNone(lock.project_lock({"output": None}))
        self.assertIsNone(lock.project_lock({"output": {}}))

    def test_project_lock_uses_configured_output_dir(self):
        project_lock = lock.project_lock(
            {"output": {"dir": str(self.log_dir)}})
        self.assertIsNotNone(project_lock)
        self.assertEqual(str(self.log_dir / lock.LOCK_FILE_NAME),
                         project_lock.path)

    def test_acquire_failure_when_log_dir_is_a_file(self):
        blocker = Path(self._tmp.name) / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        with self.assertRaises(lock.LockError):
            lock.ProjectLock(str(blocker)).acquire()


if __name__ == "__main__":
    unittest.main()
