# -*- coding: utf-8 -*-
"""只实现少量访问器的 Config 替身。

有些防御性分支要求"配置值为空"，而真实 Config 的默认值会补上空串；直接
构造配置文件无法触达，因此用显式替身暴露该输入形态。
"""


class StubConfig(object):
    """按 (section, key) 返回预设路径值的配置替身。

    Args:
        paths (dict): ``(section, key) -> str`` 的路径值。
        lib_dirs (dict): ``section -> list[str]`` 的库目录。
    """

    def __init__(self, paths=None, lib_dirs=None):
        """保存预设值。"""
        self.paths = dict(paths or {})
        self.lib_dirs = dict(lib_dirs or {})

    def path(self, section, key, default=""):
        """返回预设路径值；未预设时返回 default。"""
        return self.paths.get((section, key), default)

    def get_list(self, section, key):
        """返回预设的列表值。"""
        return list(self.lib_dirs.get(section, []))
