# -*- coding: utf-8 -*-
"""假可执行文件生成：在临时目录里造一个 PATH 目录。

unit 测试只用它让 ``shutil.which`` 找到工具名（真正执行的是 FakeCommandRunner，
不会启动这些文件）；冒烟/探针需要真实子进程时，脚本内容由调用方给出。
"""

import os
import shutil

from tests.support.pkg.fs import ensure_parent, write_text


def write_fake_executable(path, body=None):
    """写一个可执行的 POSIX shell 脚本。

    Args:
        path (str): 目标路径。
        body (list[str]): 脚本正文行；None/空表示 ``exit 0``。

    Returns:
        str: 写入的文件路径。
    """
    lines = body if body else ["exit 0"]
    ensure_parent(path)
    write_text(path, "#!/bin/sh\n" + "\n".join(lines) + "\n")
    os.chmod(path, 0o755)
    return path


class FakeBin(object):
    """临时 PATH 目录，按需创建假工具。

    Args:
        root (str): 临时根目录。
        names (iterable[str]): 初始要创建的工具名。
    """

    def __init__(self, root, names=()):
        """初始化假 PATH 目录。

        Args:
            root (str): 临时根目录。
            names (iterable[str]): 初始要创建的工具名。
        """
        self.root = root
        self.bindir = os.path.join(root, "bin")
        if not os.path.isdir(self.bindir):
            os.makedirs(self.bindir)
        for name in names:
            self.install(name)

    def install(self, name, body=None):
        """创建一个假工具文件。

        Args:
            name (str): 工具名（如 ``cmake``）。
            body (list[str]): 脚本正文行；None 表示 ``exit 0``。

        Returns:
            str: 假工具路径。
        """
        path = write_fake_executable(os.path.join(self.bindir, name), body)
        if os.name == "nt":
            shutil.copyfile(path, path + ".exe")
        return path

    def path_env(self):
        """返回把本目录放在最前的 PATH 值。

        Returns:
            str: 新的 PATH 字符串。
        """
        return self.bindir + os.pathsep + os.environ.get("PATH", "")

    def tool_path(self, name):
        """返回产品 ``shutil.which`` 会看到的假工具路径。

        与产品使用同一个查找函数，避免 Windows 的 PATHEXT（.EXE）与大小写
        差异让断言漂移。

        Args:
            name (str): 工具名。

        Returns:
            str: 找到的路径；不存在时返回空字符串。
        """
        return shutil.which(name, path=self.path_env()) or ""

    def remove(self, name):
        """删除假工具（含 Windows 的 .exe 变体），模拟工具缺失。

        Args:
            name (str): 工具名。
        """
        for candidate in (name, name + ".exe", name + ".EXE"):
            target = os.path.join(self.bindir, candidate)
            if os.path.exists(target):
                os.unlink(target)
