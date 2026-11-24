# -*- coding: utf-8 -*-
"""测试替身：假外部可执行文件与规则容器桩。

测试约定替身集中在 tests/support/ 并命名 Fake<接口>/Stub<接口>，
测试文件里不再内联定义替身。
"""

import os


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
