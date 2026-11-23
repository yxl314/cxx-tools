# -*- coding: utf-8 -*-
"""测试用：按路径加载 ``tools/`` 下的门禁模块。"""

import importlib.util
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def load_tool(name):
    """加载 ``tools/<name>.py`` 并返回模块对象。

    Args:
        name (str): 工具名（不含扩展名）。

    Returns:
        module: 已加载模块。
    """
    path = os.path.join(REPO_ROOT, "tools", name + ".py")
    spec = importlib.util.spec_from_file_location("test_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
