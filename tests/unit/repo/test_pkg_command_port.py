# -*- coding: utf-8 -*-
"""架构契约：pkg 的外部命令只能经显式端口执行。

回归守卫。曾经各模块用 ``from ..support.run import run`` 取模块级名字：测试
只能逐个补丁消费者，生产代码没有可注入的执行策略。现在端口由
:class:`cxx_tools.pkg.core.Packager` 创建一次并沿构造链下传，这条测试把
"退回模块级出口"钉死。
"""

import ast
import os
import unittest

from tests.support.bootstrap import REPO_ROOT

PKG_ROOT = os.path.join(REPO_ROOT, "src", "cxx_tools", "pkg")


def _pkg_sources():
    """枚举 pkg 下的 Python 源文件（跳过 __pycache__）。"""
    for base, dirs, files in os.walk(PKG_ROOT):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in sorted(files):
            if name.endswith(".py"):
                yield os.path.join(base, name)


def _support_run_imports(path):
    """返回文件里从 ``support.run`` 导入的符号名列表。"""
    with open(path, "r", encoding="utf-8") as stream:
        tree = ast.parse(stream.read())
    names = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.ImportFrom) and node.module and
                node.module.endswith("support.run")):
            names.extend(alias.name for alias in node.names)
    return names


class TestPackageCommandPort(unittest.TestCase):
    """端口是 pkg 唯一的子进程出口。"""

    def test_support_run_module_has_no_module_level_command_function(self):
        """support.run 只提供端口类，不再导出模块级 ``run``。"""
        from cxx_tools.pkg.support import run as port_module

        self.assertFalse(hasattr(port_module, "run"))
        self.assertTrue(callable(port_module.CommandPort().run))

    def test_no_pkg_module_imports_module_level_command_function(self):
        """没有模块再依赖模块级 ``run``：执行策略只能经端口注入。"""
        offenders = []
        for path in _pkg_sources():
            if "run" in _support_run_imports(path):
                offenders.append(os.path.relpath(path, REPO_ROOT))
        self.assertEqual(
            [], offenders,
            "外部命令必须经 CommandPort 执行，不能导入模块级 run")


if __name__ == "__main__":
    unittest.main()
