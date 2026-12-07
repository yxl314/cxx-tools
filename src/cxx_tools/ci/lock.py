# -*- coding: utf-8 -*-
"""项目级运行锁：同一项目的两个 cxx-ci 实例互斥。

两个实例同时跑同一份 ``ci.toml`` 会互相破坏：一方 clean 删除另一方正在使用
的构建目录、双方覆盖同一份日志（CI3-8）。这里用操作系统文件锁
（POSIX ``flock`` / Windows ``msvcrt.locking``）在
``<output.dir>/.cxx-ci.lock`` 上互斥：

- 进程退出（包括崩溃、Ctrl-C）时锁由操作系统自动释放，不会留下需要手工
  清理的僵尸锁；
- 拿不到锁时抛 :class:`LockError`，命令行按"用法错误"退出 2 并提示；
- ``--check-config``/``--dry-run`` 是只读的，不加锁，也不创建日志目录。

锁文件放在 ``output.dir`` 而不是构建目录：clean 会删除构建目录，而
``output.dir`` 是工具自己的产物目录（且已被限制在项目根内）。

平台差异（``flock``/``msvcrt.locking``、Windows 字节锁偏移、PID 写入）统一
在 :mod:`cxx_tools.common.lock`；本模块只保留 ci 自己的锁位置、错误文案与
异常类型（``LockError`` 属于配置错误，退出码 2）。
"""

import os

from ..common import lock as common_lock
from ..common.errors import ConfigError


#: 锁文件名；位于 ``output.dir`` 内。
LOCK_FILE_NAME = ".cxx-ci.lock"


class LockError(ConfigError):
    """同一项目的另一个 cxx-ci 实例正在运行（命令行映射为退出码 2）。"""


def lock_path_for(log_dir):
    """返回日志目录下的锁文件路径。

    Args:
        log_dir (str): ``[output].dir`` 解析后的绝对路径。

    Returns:
        str: 锁文件绝对路径。
    """
    return os.path.join(log_dir, LOCK_FILE_NAME)


class ProjectLock(object):
    """``<output.dir>/.cxx-ci.lock`` 上的非阻塞独占锁。"""

    def __init__(self, log_dir):
        """初始化。

        Args:
            log_dir (str): 日志目录（``[output].dir``）；锁文件放在其中。
        """
        self.log_dir = log_dir
        self.path = lock_path_for(log_dir)
        self._held = None

    def acquire(self):
        """获取锁；已被其它实例持有时抛 :class:`LockError`。

        Raises:
            LockError: 锁被占用、日志目录无法创建或锁文件无法打开。
        """
        held = common_lock.FileLock(self.path, "project")
        try:
            held.acquire()
        except common_lock.LockError as exc:
            if "cannot create" in str(exc):
                raise LockError(
                    "cannot create project lock {0}: {1}".format(
                        self.path, exc))
            raise LockError(
                "another cxx-ci instance is already running for this project "
                "(lock: {0}): {1}. Concurrent runs share the build directory "
                "and log files and corrupt each other; wait for the other run "
                "to finish or use a separate project copy/config".format(
                    self.path, exc))
        self._held = held
        return self

    def release(self):
        """释放锁；未持有时什么都不做。"""
        held = self._held
        self._held = None
        if held is not None:
            held.release()

    def __enter__(self):
        """支持 ``with ProjectLock(...)`` 用法。"""
        return self.acquire()

    def __exit__(self, exc_type, exc, traceback):
        """退出上下文时释放锁。"""
        self.release()
        return False


def project_lock(cfg):
    """按配置返回项目锁；没有配置日志目录时返回 None。

    配置加载器总会给出 ``output.dir``；这里容忍缺失是为了让直接构造最小
    配置字典的调用方与测试不必为了加锁补字段。

    Args:
        cfg (dict): 完整配置。

    Returns:
        ProjectLock | None: 项目锁；没有日志目录时为 None。
    """
    log_dir = (cfg.get("output") or {}).get("dir")
    if not log_dir:
        return None
    return ProjectLock(log_dir)
