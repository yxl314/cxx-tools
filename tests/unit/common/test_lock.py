# -*- coding: utf-8 -*-
"""common/lock 的单元测试：通用文件锁的互斥、释放与 PID 记录。"""

from pathlib import Path
import os
import tempfile
import unittest

from cxx_tools.common import lock
from tests.support.pkg.platform import requires_symlinks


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


class TestFileLockSymlink(unittest.TestCase):
    """锁文件是符号链接时必须拒绝，绝不开放/截断链接目标（V2 回归）。

    ``FileLock.acquire`` 打开锁文件后会 ``ftruncate(0)`` 写 PID；旧实现直接
    ``os.open`` 跟随链接，仓库里提交一个 ``.cxx-ci.lock -> ../../重要文件``
    就能把项目外任意文件截断成 PID。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    @requires_symlinks("链接文件的拒绝语义依赖符号链接")
    def test_symlink_lock_file_is_rejected_and_target_untouched(self):
        target = self.root / "victim.txt"
        target.write_text("IMPORTANT USER DATA\n", encoding="utf-8")
        link = self.root / "run.lock"
        os.symlink(str(target), str(link))
        held = lock.FileLock(str(link), "project")
        with self.assertRaises(lock.LockError) as caught:
            held.acquire()
        message = str(caught.exception)
        self.assertIn("symbolic link", message)
        self.assertIn(str(link), message)
        # 目标内容必须原样保留（旧实现会被截断成 PID）。
        self.assertEqual("IMPORTANT USER DATA\n",
                         target.read_text(encoding="utf-8"))
        self.assertIsNone(held._fd)

    @requires_symlinks("链接文件的拒绝语义依赖符号链接")
    def test_dangling_symlink_lock_file_is_rejected(self):
        missing = self.root / "missing-target"
        link = self.root / "run.lock"
        os.symlink(str(missing), str(link))
        with self.assertRaises(lock.LockError) as caught:
            lock.FileLock(str(link)).acquire()
        self.assertIn("symbolic link", str(caught.exception))
        # 链接本身也不能被删除/替换，目标不能被创建。
        self.assertTrue(os.path.islink(str(link)))
        self.assertFalse(missing.exists())

    @requires_symlinks("链接文件的拒绝语义依赖符号链接")
    def test_regular_lock_file_is_still_created(self):
        """普通路径（含父目录待创建）行为不变。"""
        path = self.root / "sub" / "run.lock"
        held = lock.FileLock(str(path))
        try:
            held.acquire()
            self.assertTrue(path.is_file())
            self.assertEqual(str(os.getpid()),
                             path.read_text(encoding="utf-8").strip())
        finally:
            held.release()


if __name__ == "__main__":
    unittest.main()
