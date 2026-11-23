# -*- coding: utf-8 -*-
"""测试替身：Popen 桩、假外部可执行文件。

测试约定替身集中在 tests/support/ 并命名 Fake<接口>/Stub<接口>，
测试文件里不再内联定义替身。
"""

import os


class FakeProc:
    """``subprocess.Popen`` 的桩：记录 wait/terminate/kill 调用。"""

    def __init__(self, pid=4242):
        self.pid = pid
        self.waits = []
        self.terminated = False
        self.killed = False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        return 0

    def poll(self):
        return 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


class StubbornProc(FakeProc):
    """第一次 wait 抛超时、之后退出的进程桩。"""

    def __init__(self):
        super().__init__()
        self.wait_calls = 0

    def wait(self, timeout=None):
        import subprocess
        self.waits.append(timeout)
        self.wait_calls += 1
        if self.wait_calls == 1:
            raise subprocess.TimeoutExpired("demo", timeout)
        return 0


class FakePopen:
    """可控的 Popen 桩：测试用 ``mock.patch`` 替换真实 Popen。"""

    def __init__(self, returncode=0, pid=1234, poll_value=0):
        self.returncode = returncode
        self.pid = pid
        self.poll_value = poll_value
        self.wait_calls = 0
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.poll_value

    def wait(self, timeout=None):
        self.wait_calls += 1
        return self.returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def write_fake_tool(directory, name, body, batch_body=None):
    """写一个跨平台的假外部工具脚本。

    POSIX 写 ``#!/bin/sh`` 脚本；Windows 同时写无扩展名文件与 ``.bat``。

    Args:
        directory (Path): 放置工具的目录。
        name (str): 工具名。
        body (str): POSIX 脚本体。
        batch_body (str | None): Windows 批处理体；None 时与 body 相同。

    Returns:
        Path: 写出的 POSIX 脚本路径。
    """
    script = directory / name
    script.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    script.chmod(0o755)
    if os.name == "nt":
        bat = directory / (name + ".bat")
        bat.write_text("@echo off\r\n" + (batch_body if batch_body is not None
                                          else body) + "\r\n",
                       encoding="utf-8")
    return script


def write_fake_python_tool(directory, name, code):
    """写一个以当前解释器启动的假工具，避免依赖宿主机的 sh/coreutils。

    Args:
        directory (Path): 放置工具的目录。
        name (str): 工具名。
        code (str): Python 源代码（不含 shebang）。

    Returns:
        Path: 写出的脚本路径。
    """
    import sys
    script = directory / name
    script.write_text("#!" + sys.executable + "\n" + code, encoding="utf-8")
    script.chmod(0o755)
    return script


def fake_tool_env(directory):
    """返回只暴露假工具目录的 PATH 环境。

    POSIX 上清空其余环境变量，保证用不到宿主机的真工具；Windows 上保留
    SystemRoot/COMSPEC（.bat 启动器需要），只把 PATH 指向假工具目录。

    Args:
        directory (Path): 放假工具的目录。

    Returns:
        tuple[dict, bool]: 环境变量映射，以及 patch.dict 是否应 clear。
    """
    if os.name == "nt":
        env = dict(os.environ)
        env["PATH"] = str(directory)
        return env, False
    return {"PATH": str(directory)}, True


class FakeTimeoutPopen(FakePopen):
    """首次 wait 抛超时、之后正常退出的 Popen 桩（模拟运行超时）。"""

    def __init__(self, returncode=0):
        super().__init__(returncode=returncode, poll_value=None)
        self._timed_out = False

    def poll(self):
        return None

    def wait(self, timeout=None):
        import subprocess
        self.wait_calls += 1
        if not self._timed_out:
            self._timed_out = True
            raise subprocess.TimeoutExpired("demo", timeout)
        return self.returncode


class FakeGuardedRuleList(list):
    """规则名容器桩：第一次 contains 为真、第二次为假。

    ``compat.check_file`` 先在门槛处判断规则是否启用、再由内部 ``_add`` 二次
    防御性判断。正常调用两者结论一致；该桩用于覆盖 ``_add`` 的防御分支
    （注入"门槛通过但记录时已不在 enabled 里"的不一致状态）。
    """

    def __init__(self, rules, flip="lambda"):
        super().__init__(rules)
        self.flip = flip
        self.hits = 0

    def __contains__(self, item):
        if item == self.flip:
            self.hits += 1
            return self.hits == 1
        return super().__contains__(item)
