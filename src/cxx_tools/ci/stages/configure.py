"""configure 阶段。"""

import os

from ..errors import StageError

from ..steps import Step, build_units
from .base import Stage


class ConfigureStage(Stage):
    """为每个构建单元生成构建脚本（cmake 或 qmake）。"""

    name = "configure"

    def skip_reason(self, cfg):
        """自定义构建模式下不生成构建脚本。

        Args:
            cfg (dict): 完整配置。

        Returns:
            str | None: 跳过原因；自动模式下为 None。
        """
        if cfg["build_config"]["mode"] != "auto":
            return "custom build"
        return None

    def plan(self, cfg, jobs):
        """返回每个构建单元的 configure 命令。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度（configure 不使用）。

        Returns:
            list: :class:`Step` 列表。
        """
        steps = []
        for label, unit in build_units(cfg):
            if unit["build_system"] == "cmake":
                source = os.path.dirname(unit["project_file"])
                base = [cfg["tools"]["cmake"], source]
            else:
                base = [cfg["tools"]["qmake"], unit["project_file"]]
            steps.append(Step(
                label="{0}:configure".format(label),
                command=tuple(base + list(unit["configure_args"])),
                cwd=unit["build"],
                log_name="configure" if label == "main" else "configure-test",
                mode=cfg["output"]["build"]))
        return steps

    def tools(self, cfg):
        """返回 configure 需要的构建系统工具。

        Args:
            cfg (dict): 完整配置。

        Returns:
            list[str]: cmake 或 qmake 命令。
        """
        names = []
        for _label, unit in build_units(cfg):
            names.append(cfg["tools"]["cmake"] if unit["build_system"] == "cmake"
                         else cfg["tools"]["qmake"])
        return names

    def execute(self, cfg, env, jobs):
        """逐个单元执行 configure，每步之前才建它自己的构建目录。

        目录若在 prepare 里一次性建好，主工程 configure 失败时，测试工程的空
        目录已经存在——随后 ``--steps build`` 的单步运行会因为"目录在"而放行，
        等于把一个失败的 configure 当成成功。

        Args:
            cfg (dict): 完整配置。
            env (dict): 环境变量。
            jobs (int): 并行度。

        Returns:
            bool: 全部成功返回 True。

        Raises:
            StageError: 构建目录无法创建。
        """
        env = self.prepare(cfg, env, jobs)
        units = dict(build_units(cfg))
        steps = self.plan(cfg, jobs)
        for step in steps:
            unit = units["test_project" if step.label.startswith("test_project:")
                         else "main"]
            build = unit["build"]
            if not os.path.isdir(build):
                try:
                    os.makedirs(build)
                except OSError as exc:
                    raise StageError(
                        "cannot create build dir {0}: {1}".format(build, exc))
            if not self._run_steps(cfg, env, [step]):
                return False
        return True
