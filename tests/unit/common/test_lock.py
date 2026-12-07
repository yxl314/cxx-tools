# -*- coding: utf-8 -*-
"""common/lock 的单元测试：通用文件锁的互斥、释放与 PID 记录。"""

from pathlib import Path
import os
import tempfile
import unittest

from cxx_tools.common import lock


class TestFileLock(unittest.TestCase):
    """同一锁文件上的非阻塞独占锁。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.lock_path = str(Path(self._tmp.name) / "sub" / "run.lock")
        self._locks = []

    def tearDown(self):
        # Windows 上仍打开的锁文件句柄会阻止临时目录删除（CRT 打开文件不带
        # FILE_SHARE_DELETE），所以必须在 cleanup 之前显式释放本次测试持有的锁。
        for held in self._locks:
            held.release()
        self._locks.clear()
        self._tmp.cleanup()

    def _acquire(self, path=None, label="resource"):
        """获取并登记一把锁；tearDown 统一释放。"""
        held = lock.FileLock(path or self.lock_path, label)
        self._locks.append(held)
        held.acquire()
        return held

    def test_acquire_creates_parent_directory_and_lock_file(self):
        self._acquire()
        path = Path(self.lock_path)
        self.assertTrue(path.is_file())
        self.assertTrue(path.parent.is_dir())

    def test_lock_file_contains_pid(self):
        self._acquire()
        self.assertEqual(
            Path(self.lock_path).read_text(encoding="utf-8").strip(),
            str(os.getpid()))

    def test_second_instance_is_rejected(self):
        self._acquire()
        second = lock.FileLock(self.lock_path)
        with self.assertRaises(lock.LockError) as caught:
            second.acquire()
        message = str(caught.exception)
        self.assertIn("cannot acquire resource lock", message)
        self.assertIn(self.lock_path, message)
        # 调用方的通用错误收口（except OSError）能接住并发冲突。
        self.assertIsInstance(caught.exception, OSError)
        self.assertIsNone(second._fd)

    def test_release_allows_reacquire(self):
        first = lock.FileLock(self.lock_path)
        first.acquire()
        first.release()
        self._acquire()

    def test_release_without_acquire_is_noop(self):
        lock.FileLock(self.lock_path).release()

    def test_context_manager_releases(self):
        with lock.FileLock(self.lock_path):
            with self.assertRaises(lock.LockError):
                lock.FileLock(self.lock_path).acquire()
        # 退出上下文后应能重新获取。
        self._acquire()

    def test_acquire_failure_when_parent_is_a_file(self):
        blocker = Path(self._tmp.name) / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        with self.assertRaises(lock.LockError):
            lock.FileLock(str(blocker / "run.lock")).acquire()

    def test_windows_lock_offset_is_after_pid_content(self):
        # Windows 的字节范围锁放在内容之后，锁文件里的 PID 才能被其它进程读取。
        self.assertGreaterEqual(lock.LOCK_OFFSET, 4096)


if __name__ == "__main__":
    unittest.main()
