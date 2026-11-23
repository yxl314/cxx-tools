"""clean 阶段。"""

import os
import shutil

from ..command import display_path

from .base import Stage


class CleanStage(Stage):
    """删除配置指定的清理目标。

    这是唯一一个不是"执行命令"的阶段（删除用 shutil，跨平台且不依赖 shell），
    因此它自己实现 ``execute``。``describe`` 与 ``execute`` 读同一个
    ``_targets``，dry-run 显示的对象与实际删除的对象不会不一致。
    """

    name = "clean"

    def _targets(self, cfg):
        """返回要删除的路径列表。

        Args:
            cfg (dict): 完整配置。

        Returns:
            list[str]: 清理目标绝对路径。
        """
        return list(cfg["clean_targets"])

    def plan(self, cfg, jobs):
        """返回空列表：本阶段不执行命令。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度（本阶段不使用）。

        Returns:
            list: 恒为空列表。
        """
        return []

    def describe(self, cfg, jobs):
        """返回将被删除的路径。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度（本阶段不使用）。

        Returns:
            list[str]: dry-run 输出行。
        """
        targets = self._targets(cfg)
        if not targets:
            return ["clean: nothing"]
        return ["clean: {0}".format(
            ", ".join(display_path(path, cfg["root"]) for path in targets))]

    def execute(self, cfg, env, jobs):
        """逐个删除目标路径。

        Args:
            cfg (dict): 完整配置。
            env (dict): 环境变量（本阶段不使用）。
            jobs (int): 并行度（本阶段不使用）。

        Returns:
            bool: 全部删除成功返回 True。
        """
        targets = self._targets(cfg)
        if not targets:
            print("[clean] nothing to remove")
            return True
        removed = 0
        for path in targets:
            display = display_path(path, cfg["root"])
            if not os.path.lexists(path):
                print("[clean] skip {0} (missing)".format(display))
                continue
            try:
                if os.path.islink(path) or not os.path.isdir(path):
                    os.remove(path)
                else:
                    shutil.rmtree(path)
            except OSError as exc:
                print("[clean] cannot remove {0}: {1}".format(display, exc))
                return False
            print("[clean] removed {0}".format(display))
            removed += 1
        print("[clean] removed {0} path(s)".format(removed))
        return True
