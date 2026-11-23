# -*- coding: utf-8 -*-
"""受控的假子进程：用于覆盖 ``common.process.run_capture`` 的中断清理分支。

这些用例需要模拟"communicate 被 KeyboardInterrupt 打断"，真实子进程做不到
稳定复现，因此把 subprocess.Popen 换成只返回预设行为的替身。替身只改一处
模块属性，并在清理阶段恢复。
"""

import cxx_tools.common.process as process_module


class FakeProcess(object):
    """``subprocess.Popen`` 的最小替身：第一次 communicate 抛 KeyboardInterrupt。"""

    def __init__(self, exited=False):
        """初始化状态。

        Args:
            exited (bool): True 表示 communicate 被打断时进程已经结束。
        """
        self.returncode = 0
        self.killed = False
        self.exited = exited
        self.communicate_calls = 0

    def poll(self):
        """运行中返回 None；已被 kill 或已结束返回退出码。"""
        return self.returncode if (self.killed or self.exited) else None

    def kill(self):
        """记录 kill 调用。"""
        self.killed = True

    def communicate(self):
        """第一次抛 KeyboardInterrupt，之后返回空输出。"""
        self.communicate_calls += 1
        if self.communicate_calls == 1:
            raise KeyboardInterrupt()
        return b"", None


def install(case, exited=False):
    """把 command 模块使用的 Popen 换成 FakeProcess，并登记清理。

    Args:
        case (unittest.TestCase): 当前用例，用于 addCleanup 恢复。
        exited (bool): True 表示 communicate 被打断时进程已经结束。

    Returns:
        FakeProcess: 注入的假进程。
    """
    process = FakeProcess(exited=exited)
    original = process_module.subprocess.Popen
    process_module.subprocess.Popen = lambda *args, **kwargs: process
    case.addCleanup(setattr, process_module.subprocess, "Popen", original)
    return process
