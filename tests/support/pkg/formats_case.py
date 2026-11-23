# -*- coding: utf-8 -*-
"""pkg 包格式测试的公共临时目录夹具。

deb/rpm/tar/run 四个格式的用例都要"临时目录 + staging + out"（deb/rpm 还要
work 目录与假工具链）；这些与格式语义无关的样板集中在这里。
"""

import os
import shutil
import tempfile
import unittest

from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fs import write_text


class FormatTestCase(unittest.TestCase):
    """准备 staging/out 目录的包格式测试基类。

    Attributes:
        prefix (str): 临时目录前缀，便于定位泄漏的目录。
        stage_paths (tuple): staging 下的一级路径。
        stage_files (tuple): ``(相对 stage 的路径, 内容)`` 文件清单。
        with_work (bool): 是否创建 ``self.work`` 工作目录。
        with_chain (bool): 是否安装假工具链 ``self.chain``。
    """

    prefix = "cxx-pkg-format-"
    stage_paths = ("opt", "demo")
    stage_files = (("app", "app\n"),)
    with_work = False
    with_chain = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=self.prefix)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        for name, content in self.stage_files:
            path = os.path.join(self.stage, *self.stage_paths, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write_text(path, content)
        self.out = os.path.join(self.tmp, "dist")
        os.makedirs(self.out)
        if self.with_work:
            self.work = os.path.join(self.tmp, "work")
            os.makedirs(self.work)
        if self.with_chain:
            self.chain = use_fake_toolchain(self, self.tmp)

    def restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，用于模拟工具缺失。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir
