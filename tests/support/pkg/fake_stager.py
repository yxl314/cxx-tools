# -*- coding: utf-8 -*-
"""Stager 接口的测试桩：只提供依赖收集器需要的字段。"""


class StubStager(object):
    """按 Stager 的公开属性实现的最小桩。

    Args:
        root (str): staging 根目录。
        lib_dir (str): staging 内的 lib 目录。
        app_path (str): 主程序路径。
    """

    def __init__(self, root, lib_dir=None, app_path=""):
        """保存桩字段。

        Args:
            root (str): staging 根目录。
            lib_dir (str): staging 内的 lib 目录；缺省为 root。
            app_path (str): 主程序路径。
        """
        self.root = root
        self.lib_dir = root if lib_dir is None else lib_dir
        self.app_path = app_path
