# -*- coding: utf-8 -*-
"""跨平台文件锁：同一资源的多个进程互斥。

多个命令行实例同时处理同一项目时会互相破坏共享产物（暂存区、报告、
构建目录）。这里用操作系统文件锁（POSIX ``flock`` / Windows
``msvcrt.locking``）在调用方指定的锁文件上做非阻塞独占：

- 进程退出（包括崩溃、Ctrl-C）时锁由操作系统自动释放，不会留下需要手工
  清理的僵尸锁；
- 拿不到锁时抛 :class:`LockError`，调用方自行映射退出码（standardize /
  ci 都按"配置/运行环境错误"退出 2）；
- 锁文件里写入持锁进程的 PID，方便人工排查锁的持有者。

各工具自己的锁语义（锁文件名、错误文案、是否只读运行也加锁）留在各自模块，
公共实现只负责平台差异。
"""

import os

try:  # pragma: no cover - 平台分支，两个平台各只走一边
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:  # pragma: no cover - 平台分支
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


#: Windows 字节范围锁的偏移（位于 PID 内容之后、通常也超出 EOF）。
#:
#: ``msvcrt.locking`` 锁的是"从当前文件位置起的 N 字节"，而 Windows 的字节
#: 范围锁会同时阻止**其它句柄**读写被锁字节。若锁偏移 0，锁文件里写着的 PID
#: 就再也读不出来（另一进程读取直接 PermissionError），失去"方便人工排查锁
#: 持有者"的意义。把锁放在内容之后既保留可读的 PID，也不影响互斥语义；偏移
#: 超出 EOF 是允许的（LockFile 不要求区域已存在）。
LOCK_OFFSET = 4096


class LockError(OSError):
    """锁被其它进程持有，或锁文件无法创建/加锁。

    继承 :class:`OSError`：与文件系统错误同一大类，调用方的通用错误收口
    （``except OSError``）会把它映射成"运行环境错误"而不是崩溃。
    """


class FileLock(object):
    """锁文件上的非阻塞独占锁。

    用法::

        with FileLock(path, "project"):
            ...

    ``acquire`` 失败时抛 :class:`LockError`；重复 ``acquire`` 同一实例是
    未定义行为（调用方不应这样用）。
    """

    def __init__(self, path, label="resource"):
        """初始化。

        Args:
            path (str): 锁文件路径；父目录不存在时会创建。
            label (str): 错误信息里的资源名（如 ``project``）。
        """
        self.path = path
        self.label = label
        self._fd = None

    def acquire(self):
        """获取锁；已被其它进程持有时抛 :class:`LockError`。

        Returns:
            FileLock: ``self``，便于链式/上下文使用。

        Raises:
            LockError: 锁被占用、锁文件所在目录无法创建或锁文件无法打开。
        """
        directory = os.path.dirname(self.path)
        try:
            if directory:
                os.makedirs(directory, exist_ok=True)
            self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            raise LockError(
                "cannot create lock file {0}: {1}".format(self.path, exc))
        try:
            self._lock()
        except OSError as exc:
            try:
                os.close(self._fd)
            finally:
                self._fd = None
            raise LockError(
                "cannot acquire {0} lock {1}: {2}".format(
                    self.label, self.path, exc))
        self._write_pid()
        return self

    def _lock(self):
        """按平台加非阻塞独占锁；失败时抛 OSError。"""
        if fcntl is not None:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        if msvcrt is not None:  # pragma: no cover - Windows
            # 在内容之后（LOCK_OFFSET）锁 1 字节：不要锁偏移 0，否则锁文件里
            # 的 PID 对其它进程不可读。区域可以超出 EOF。
            os.lseek(self._fd, LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
            return
        raise OSError("file locking is not supported on this platform")

    def _write_pid(self):
        """把当前进程号写进锁文件，方便人工排查锁的持有者（尽力而为）。"""
        try:
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.ftruncate(self._fd, 0)
            os.write(self._fd, "{0}\n".format(os.getpid()).encode("ascii"))
        except OSError:
            pass

    def release(self):
        """释放锁；未持有时什么都不做。"""
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:  # pragma: no cover - Windows
                os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self):
        """支持 ``with FileLock(...)`` 用法。"""
        return self.acquire()

    def __exit__(self, exc_type, exc, traceback):
        """退出上下文时释放锁。"""
        self.release()
        return False
