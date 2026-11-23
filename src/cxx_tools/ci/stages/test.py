"""test 阶段。"""

import os

from ..errors import StageError

from ..steps import (Step, as_command, command_executable,
                     expand_executables)
from .base import Stage


class TestStage(Stage):
    """运行 ctest、gtest、QTest 或自定义测试命令。"""

    name = "test"
    # 一条用例失败不影响其余用例报告：CI 想一次看到全部失败
    stop_on_first_failure = False

    def skip_reason(self, cfg):
        """没有配置测试时跳过。

        Args:
            cfg (dict): 完整配置。

        Returns:
            str | None: 跳过原因；有测试时为 None。
        """
        test = cfg["test"]
        if test is None or test["framework"] == "none":
            return "no tests configured"
        return None

    def _steps(self, cfg, jobs, required):
        """构造测试步骤。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度。
            required (bool): 为 True 时测试可执行文件必须已存在。

        Returns:
            list: :class:`Step` 列表。
        """
        test = cfg["test"]
        mode = cfg["output"]["test"]
        if test["framework"] == "ctest":
            command = [cfg["tools"]["ctest"], "--output-on-failure"]
            if jobs and jobs > 0:
                command.extend(["--parallel", str(jobs)])
            command.extend(test["args"])
            return [Step(label="test", command=tuple(command), cwd=test["cwd"],
                         log_name="test-ctest", mode=mode)]
        if test["framework"] in ("gtest", "qtest"):
            names = expand_executables(test["executables"], cfg["root"], required)
            return [Step(label="test-{0}".format(index),
                         command=tuple([name] + list(test["args"])),
                         cwd=test["cwd"], log_name="test-{0}".format(index),
                         mode=mode)
                    for index, name in enumerate(names, 1)]
        return [Step(label="test-{0}".format(index),
                     command=as_command(command),
                     cwd=test["cwd"], log_name="test-{0}".format(index), mode=mode)
                for index, command in enumerate(test["commands"], 1)]

    def plan(self, cfg, jobs):
        """返回测试命令。

        gtest/qtest 的可执行文件由 build 阶段产出，dry-run 时可能还不存在：
        此时按模式串显示，执行时再严格展开（同一个 ``_steps``，两种模式）。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度。

        Returns:
            list: :class:`Step` 列表。
        """
        return self._steps(cfg, jobs, required=False)

    def tools(self, cfg):
        """返回测试需要的外部工具。

        只列驱动器（ctest）与自定义命令本身；gtest/qtest 的可执行文件是
        build 阶段的产物，预检时不该要求它们存在。

        Args:
            cfg (dict): 完整配置。

        Returns:
            list[str]: 需要在 PATH 中找到的命令。
        """
        test = cfg["test"]
        if test["framework"] == "ctest":
            return [cfg["tools"]["ctest"]]
        if test["framework"] in ("gtest", "qtest"):
            return []
        executables = []
        for command in test["commands"]:
            executable = command_executable(command)
            if executable:
                executables.append(executable)
        return executables

    def prepare(self, cfg, env, jobs):
        """准备测试环境：无头 Qt、配置里的环境变量、JOBS。

        Args:
            cfg (dict): 完整配置。
            env (dict): 进入本阶段时的环境变量。
            jobs (int): 并行度。

        Returns:
            dict: 合并后的环境变量。

        Raises:
            StageError: 测试工作目录不存在。
        """
        test = cfg["test"]
        cwd = test["cwd"]
        if not os.path.isdir(cwd):
            raise StageError("test cwd does not exist: {0}".format(cwd))
        result = dict(env)
        if test["framework"] == "qtest":
            result.setdefault("QT_QPA_PLATFORM", "offscreen")
        result.update(test["env"])
        result["JOBS"] = str(jobs)
        return result

    def execute(self, cfg, env, jobs):
        """执行测试；gtest/qtest 的可执行文件此时必须已存在。

        Args:
            cfg (dict): 完整配置。
            env (dict): 环境变量。
            jobs (int): 并行度。

        Returns:
            bool: 全部测试命令成功返回 True。
        """
        env = self.prepare(cfg, env, jobs)
        return self._run_steps(cfg, env, self._steps(cfg, jobs, required=True))
