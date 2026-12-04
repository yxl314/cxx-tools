# -*- coding: utf-8 -*-
"""common 层测试的临时目录夹具。

``compile_db`` 等 common 模块的用例大多只需要“一个临时根目录”；把它收敛到
:func:`temp_root` / :class:`TempRootCase`，用例里不重复
``tempfile.TemporaryDirectory()`` + ``Path(tmp)`` 的三段式样板。
"""

import contextlib
import tempfile
import unittest
from pathlib import Path


@contextlib.contextmanager
def temp_root():
    """临时目录根（``Path``）的上下文管理器，退出时自动清理。

    Yields:
        Path: 空的临时根目录。
    """
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


class TempRootCase(unittest.TestCase):
    """把临时根目录暴露为 ``self.root`` 的用例基类。

    临时目录在 ``addCleanup`` 里清理，子类不需要再写 ``tearDown``；
    需要额外初始化的子类先调用 ``super().setUp()``。
    """

    def setUp(self):
        """创建临时根目录并登记清理。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
