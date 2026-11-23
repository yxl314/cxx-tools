# -*- coding: utf-8 -*-
"""依赖收集器接口的测试桩：记录 collect_path 调用并受控返回/失败。"""

from cxx_tools.pkg.errors import PackError


class StubCollector(object):
    """按 DependencyCollector 的公开接口实现的最小桩。

    Args:
        fail_on (list[str]): 命中的路径片段出现时抛 PackError。
    """

    def __init__(self, fail_on=None):
        """初始化桩。

        Args:
            fail_on (list[str]): 需要模拟失败的路径片段列表。
        """
        self.fail_on = list(fail_on or [])
        self.calls = []
        self.needed = set()

    def collect_path(self, path):
        """记录一次插件依赖收集调用。

        Args:
            path (str): 被收集的对象路径。

        Returns:
            set[str]: 固定的空依赖集合。

        Raises:
            PackError: path 命中 ``fail_on`` 中的片段。
        """
        self.calls.append(path)
        for needle in self.fail_on:
            if needle in path:
                raise PackError("cannot resolve dependency of %s" % path)
        return set()
