"""build 阶段。"""

import os

from ..errors import StageError

from ..steps import (Step, as_command, command_executable,
                     jobs_args, build_units)
from .base import Stage


class BuildStage(Stage):
    """编译主项目与测试工程。"""

    name = "build"

    def _custom(self, cfg):
        """返回自定义构建的 ``(命令, 工作目录)``。

        Args:
            cfg (dict): 完整配置。

        Returns:
            tuple | None: 自动模式下返回 None。
        """
        build_config = cfg["build_config"]
        if build_config["mode"] == "auto":
            return None
        if build_config["mode"] == "script":
            return as_command([build_config["script"]]), cfg["root"]
        return as_command(build_config["command"]), cfg["root"]

    def plan(self, cfg, jobs):
        """返回编译命令；自定义模式下就是那条脚本或命令。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度。

        Returns:
            list: :class:`Step` 列表。
        """
        custom = self._custom(cfg)
        if custom is not None:
            command, cwd = custom
            return [Step(label="build", command=command, cwd=cwd,
                         log_name="build", mode=cfg["output"]["build"])]
        steps = []
        for label, unit in build_units(cfg):
            args = list(unit["build_args"])
            if unit["build_system"] == "cmake":
                # 并行度交给 cmake 自己：--parallel 由 cmake 解释，不依赖生成器
                # 是不是 make 系。写 `-- -jN` 的话，VS/MSBuild 生成器会把 -jN
                # 当垃圾参数，而"能不能接 -jN"还得靠猜工具名。
                command = [cfg["tools"]["cmake"], "--build", "."]
                if jobs and jobs > 0:
                    command.extend(["--parallel", str(jobs)])
                if args:
                    # 用户参数按原生构建工具参数处理；已有 "--" 开头时原样接上。
                    command.extend(args if args[0] == "--" else ["--"] + args)
                base = command
            else:
                # 纯 make 工程没有中间层，-jN 直接给 make；nmake 不认这个参数。
                base = [cfg["tools"]["make"]] + jobs_args(
                    args, jobs, cfg["tools"]["make"])
            steps.append(Step(
                label="{0}:build".format(label),
                command=tuple(base),
                cwd=unit["build"],
                log_name="build" if label == "main" else "build-test",
                mode=cfg["output"]["build"]))
        return steps

    def tools(self, cfg):
        """返回编译需要的外部工具。

        Args:
            cfg (dict): 完整配置。

        Returns:
            list[str]: 需要从 PATH 查找的工具名列表。
        """
        custom = self._custom(cfg)
        if custom is not None:
            executable = command_executable(custom[0])
            return [executable] if executable else []
        names = []
        for _label, unit in build_units(cfg):
            names.append(cfg["tools"]["cmake"] if unit["build_system"] == "cmake"
                         else cfg["tools"]["make"])
        return names

    def prepare(self, cfg, env, jobs):
        """确认构建目录已由 configure 阶段创建。

        Args:
            cfg (dict): 完整配置。
            env (dict): 进入本阶段时的环境变量。
            jobs (int): 并行度。

        Returns:
            dict: 原样返回的环境变量。

        Raises:
            StageError: 构建目录不存在。
        """
        if self._custom(cfg) is not None:
            return env
        for _label, unit in build_units(cfg):
            if not os.path.isdir(unit["build"]):
                raise StageError(
                    "build directory does not exist; run configure first: {0}".format(
                        unit["build"]))
        return env
