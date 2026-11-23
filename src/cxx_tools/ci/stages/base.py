"""阶段基类：把"要跑什么"与"怎么跑"绑在一起。

子类实现 ``plan`` 描述要执行的步骤；默认执行由基类的 ``_run_steps`` 驱动——
执行什么、dry-run 显示什么读的是同一份结果。需要自己管理目录或非命令动作的
阶段（configure/clean）可以覆盖 ``execute``，但 ``plan`` 仍是步骤的唯一来源。
"""

from ..command import display_command, display_path, run_command


class Stage(object):
    """流水线阶段基类。

    子类实现 ``plan``，按需覆盖 ``tools``/``prepare``/``skip_reason``；默认
    执行走 ``_run_steps``，需要管理目录或非命令动作的阶段可覆盖 ``execute``。
    无论是否覆盖，``plan`` 都是本阶段步骤的唯一来源。

    Attributes:
        name (str): 阶段名，用于 ``--steps`` 与日志前缀。
        stop_on_first_failure (bool): 一条命令失败后是否中止本阶段。
    """

    name = ""
    stop_on_first_failure = True

    def plan(self, cfg, jobs):
        """返回本阶段将要执行的步骤。

        必须是纯函数：不建目录、不改环境、不执行任何命令、不检查运行期状态。
        dry-run 直接打印这里的结果。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度。

        Returns:
            list: :class:`Step` 列表。

        Raises:
            NotImplementedError: 子类没有实现本方法。
        """
        raise NotImplementedError

    def tools(self, cfg):
        """返回本阶段需要的外部工具。

        只列**外部工具**，不列本阶段自己构建出来的产物——测试可执行文件是
        build 阶段的产物，预检时不该要求它们已经存在。

        Args:
            cfg (dict): 完整配置。

        Returns:
            list: 工具名列表，可以含绝对路径。
        """
        return []

    def prepare(self, cfg, env, jobs):
        """执行前的准备：建目录、检查运行期前提、产出环境变量。

        Args:
            cfg (dict): 完整配置。
            env (dict): 进入本阶段时的环境变量。
            jobs (int): 并行度。

        Returns:
            dict: 供本阶段命令使用的环境变量。

        Raises:
            StageError: 运行期前提不满足（构建目录不存在等）。
        """
        return env

    def skip_reason(self, cfg):
        """返回跳过本阶段的原因；None 表示不跳过。

        Args:
            cfg (dict): 完整配置。

        Returns:
            str: 跳过原因；None 表示照常执行。
        """
        return None

    def describe(self, cfg, jobs):
        """返回 dry-run 要打印的行。

        Args:
            cfg (dict): 完整配置。
            jobs (int): 并行度。

        Returns:
            list[str]: 每行一个字符串。
        """
        lines = []
        for step in self.plan(cfg, jobs):
            note = ""
            if step.cwd != cfg["root"]:
                note = " (cwd={0})".format(display_path(step.cwd, cfg["root"]))
            lines.append("{0}: {1}{2}".format(
                step.label, display_command(step.command), note))
        return lines

    def execute(self, cfg, env, jobs):
        """按 ``plan`` 的结果执行。

        Args:
            cfg (dict): 完整配置。
            env (dict): 进入本阶段时的环境变量。
            jobs (int): 并行度。

        Returns:
            bool: 全部成功返回 True。

        Raises:
            StageError: 运行期前提不满足。
        """
        env = self.prepare(cfg, env, jobs)
        return self._run_steps(cfg, env, self.plan(cfg, jobs))

    def _run_steps(self, cfg, env, steps):
        """逐个执行步骤并按需汇总失败。

        Args:
            cfg (dict): 完整配置。
            env (dict): 已准备好的环境变量。
            steps (list): :class:`Step` 列表。

        Returns:
            bool: 全部成功返回 True。
        """
        if not steps:
            return True
        failed = []
        for step in steps:
            ok = run_command(
                step.command, step.cwd, env, self.name, cfg["root"],
                mode=step.mode, log_dir=cfg["output"]["dir"], log_name=step.log_name)
            if ok:
                continue
            failed.append(step)
            if self.stop_on_first_failure:
                return False
        if failed:
            print("[{0}] {1} command(s) failed:".format(self.name, len(failed)))
            for step in failed:
                print("[{0}]   {1}: {2}".format(
                    self.name, step.label, display_command(step.command)))
        return not failed
