# -*- coding: utf-8 -*-
"""standardize 项目级运行锁：同一项目的两个实例互斥（R3S-4）。

两个实例同时跑同一份 ``standardize.toml`` 会互相破坏共享产物：一方在运行
开始时清空暂存区、双方在 ``.standardize/stage/`` 与 ``standardize.diff`` 上
交错写入，最后留下"一半是 A、一半是 B"的混合暂存区——``meta.json`` 里的
hash 与暂存内容对不上，``--apply`` 整体拒绝（``staged file was modified``），
两个实例却都 rc=1 报"有差异"。

这里用通用的 :mod:`cxx_tools.common.lock` 在项目根的
``.cxx-standardize.lock`` 上做非阻塞独占锁：

- ``run``（普通模式与 ``--check``）、``--apply`` 与 ``--rename``（含
  ``--rename --apply``）都加锁：``--check`` 虽然不写源码，但会清空/重写
  暂存区与 diff；``--rename`` 会改源码、写 ``rename-backup`` 与日志，同样
  必须与写盘实例互斥（H2）；
- 拿不到锁按 ``StandardizeError`` 收口，命令行退出 2 并提示另一个实例正在
  运行；
- 进程退出（崩溃、Ctrl-C）时锁由操作系统自动释放，不留下僵尸锁。

锁文件放在**项目根**而不是暂存区内部：``run`` 开始与 ``--apply`` 收尾都会
清空/删除暂存区，锁文件若在其中会被一并删掉；POSIX 上打开的文件被删除后
锁仍留在旧 inode 上，第二个实例会创建同名新文件并"成功"加锁，互斥直接失效。
放在项目根不会参与暂存区清理，且同一项目无论暂存区配置成哪个子目录都只有
一把锁。
"""

import os
from contextlib import contextmanager

from ..common.lock import FileLock, LockError
from .errors import StandardizeError


#: 项目锁文件名；位于项目根。
LOCK_FILE_NAME = ".cxx-standardize.lock"


def lock_path(cfg):
    """返回项目锁文件路径。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: 锁文件绝对路径（项目根下）。
    """
    return os.path.join(os.path.abspath(cfg["root"]), LOCK_FILE_NAME)


@contextmanager
def project_lock(cfg):
    """获取当前项目的运行锁（上下文管理器）。

    Args:
        cfg (dict): 完整配置。

    Yields:
        FileLock: 已加锁的锁对象；退出上下文时自动释放。

    Raises:
        StandardizeError: 另一个实例正持有该项目的锁，或锁文件无法创建。
    """
    path = lock_path(cfg)
    held = FileLock(path, "project")
    try:
        held.acquire()
    except LockError as exc:
        raise StandardizeError(
            "another cxx-standardize instance is already running for this "
            "project; concurrent runs share the stage directory and diff and "
            "corrupt each other; wait for it to finish (lock: {0}): {1}".format(
                path, exc))
    try:
        yield held
    finally:
        held.release()
