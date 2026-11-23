# -*- coding: utf-8 -*-
"""宿主平台判定与跨平台进程/Shell 封装。

平台分叉集中在这里：其余模块通过 :func:`is_windows` 判断当前解释器运行在
Windows 还是 POSIX 上，测试可以替换该函数来覆盖两条分支。本模块只依赖标准
库，不 import 本包的其他模块，因而任何模块都可以安全地用它。

除平台判定外，这里还收口几处必须按平台分叉、且写错就会在 Windows 上直接崩
或行为不一致的地方：

* **Shell 包装**：POSIX 用 ``/bin/sh -c``；Windows 没有 ``/bin/sh``，需要
  ``cmd.exe /c``。Windows 上必须用字符串命令行 + ``shell=True``，因为 list
  形式会被 list2cmdline 把内层引号转义成 ``\\"``，cmd.exe 不认。
* **进程树收尾**：POSIX 向独立进程组发 SIGTERM/SIGKILL；Windows 既没有
  ``os.killpg`` 也没有进程组信号，用 ``taskkill /T /F`` 按进程树收尾。
* **可执行文件后缀**：Windows 的构建产物是 ``<target>.exe``。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess


# Windows 上没有统一的 make。按这个顺序探测 PATH，都找不到时退回 nmake。
WINDOWS_MAKE_CANDIDATES = ("mingw32-make", "make", "jom", "nmake")


# Windows 常量只在 Windows 解释器上存在。测试会在 POSIX 上 monkeypatch
# is_windows() 覆盖 Windows 分支；用 getattr 取值（POSIX 上为 0），避免
# 导入本模块时 AttributeError。私有常量：只应经由 new_process_group_kwargs()
# 使用，直接传给 Popen 在 POSIX 上是 0（合法但静默无效）。
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def is_windows() -> bool:
    """判断当前解释器是否运行在 Windows 上。

    Returns:
        bool: Windows 返回 True，POSIX 返回 False。
    """
    return os.name == "nt"


def exe_suffix() -> str:
    """返回构建产物可执行文件的平台后缀。

    Windows 上 CMake/qmake 的产物是 ``<target>.exe``；POSIX 上没有后缀。
    只返回 ``.exe``，不按完整 PATHEXT 展开：构建产物不会是 ``.bat``/``.cmd``
    脚本，把脚本后缀加进候选会把同名脚本误认成可执行产物。

    Returns:
        str: Windows 返回 ``.exe``，POSIX 返回空串。
    """
    return ".exe" if is_windows() else ""


def default_make() -> str:
    """返回本平台默认的 make 工具名。

    POSIX 上就是 ``make``。Windows 没有统一的 make：MinGW 环境提供
    ``mingw32-make``，GNU make 环境提供 ``make``，Qt 环境提供 ``jom``，
    MSVC 环境提供 ``nmake``。按 :data:`WINDOWS_MAKE_CANDIDATES` 的顺序
    探测 PATH，都找不到时退回 ``nmake``；探测只发生在 Windows 分支，POSIX
    行为不变。

    Returns:
        str: 工具名。
    """
    if not is_windows():
        return "make"
    for name in WINDOWS_MAKE_CANDIDATES:
        if shutil.which(name) is not None:
            return name
    return "nmake"


def merge_env(base, extra) -> dict[str, str]:
    """合并环境变量，Windows 上按大小写不敏感替换同名变量。

    Windows 的环境变量名大小写不敏感（``PATH`` 与 ``Path`` 是同一个变量）；
    如果直接把用户配置 ``[run].env`` 的键 ``update`` 进 ``os.environ.copy()``，
    环境块里会出现两个仅大小写不同的键，子进程实际拿到哪个由系统决定。
    这里在 Windows 上保留已有键名、只覆盖其值；POSIX 保持大小写敏感语义。

    Args:
        base (Mapping[str, str]): 基础环境（通常是 os.environ）。
        extra (Mapping[str, str]): 追加的变量。

    Returns:
        dict[str, str]: 合并后的新字典（不修改入参）。
    """
    merged = dict(base)
    if not is_windows():
        merged.update(extra)
        return merged
    existing = {key.casefold(): key for key in merged}
    for key, value in extra.items():
        current = existing.get(key.casefold())
        if current is None:
            merged[key] = value
            existing[key.casefold()] = key
        else:
            merged[current] = value
    return merged


def shell_invocation(script: str) -> tuple[list[str] | str, bool]:
    """把一条 shell 命令包装成 subprocess 可用的 (命令行, 是否 shell)。

    POSIX 返回 ``(["/bin/sh", "-c", script], False)``；Windows 返回
    ``(script, True)``。Windows 不能用 list 形式传 ``cmd.exe /c``：list 会被
    :func:`subprocess.list2cmdline` 把内层引号转义成 ``\\"``，而 cmd.exe 不认
    这种转义（实测 ``echo "a b"`` 会输出 ``\\"a b\\"``、带引号的程序路径直接
    报"不是内部或外部命令"）。字符串 + ``shell=True`` 由 Python 直接拼给
    CreateProcess，引号规则与 cmd 一致。

    Args:
        script (str): shell 命令文本。

    Returns:
        tuple[list[str] | str, bool]: 命令行，以及是否以 shell 方式执行。
    """
    if is_windows():
        return script, True
    return ["/bin/sh", "-c", script], False


def new_process_group_kwargs() -> dict:
    """返回启动独立进程组所需的 Popen 关键字参数。

    POSIX 用 ``start_new_session`` 让子进程成为新会话（进程组）的首进程；
    Windows 没有 setsid，用 ``CREATE_NEW_PROCESS_GROUP`` 标记新组，随后
    ``taskkill /T`` 才能按树收尾。

    Returns:
        dict: 传给 ``subprocess.Popen`` 的关键字参数。
    """
    if is_windows():
        return {"creationflags": _CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def taskkill_command(pid: int) -> list[str]:
    """返回按进程树强制结束进程的 Windows 命令。

    Args:
        pid (int): 进程组首进程的 PID。

    Returns:
        list[str]: ``taskkill`` 命令行。
    """
    return ["taskkill", "/T", "/F", "/PID", str(pid)]


def terminate_process_tree(proc: subprocess.Popen, timeout: int) -> None:
    """结束被测进程及其子进程。

    GUI 程序常会再拉起子进程，只 terminate 直接子进程会把它们留在后台。
    POSIX 上子进程用独立进程组启动，先 SIGTERM 再 SIGKILL；Windows 上没有
    进程组信号，用 ``taskkill /T /F`` 结束整棵进程树。

    Args:
        proc (subprocess.Popen): 被测进程。
        timeout (int): 等待退出的秒数。
    """
    if is_windows():
        _terminate_windows(proc, timeout)
    else:
        _terminate_posix(proc, timeout)


def _terminate_posix(proc: subprocess.Popen, timeout: int) -> None:
    """POSIX 分支：向进程组先发 SIGTERM，超时后再 SIGKILL。

    Args:
        proc (subprocess.Popen): 被测进程。
        timeout (int): SIGTERM 后等待退出的秒数。
    """
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except OSError:
        proc.terminate()
    try:
        proc.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        proc.kill()
    proc.wait()


def _terminate_windows(proc: subprocess.Popen, timeout: int) -> None:
    """Windows 分支：用 ``taskkill /T /F`` 结束整棵进程树。

    taskkill 自己可能不存在或被杀进程已经退出（返回非零），这两种情况都
    不能让收尾再抛异常：随后仍会 wait，必要时再 terminate/kill 兜底。

    Args:
        proc (subprocess.Popen): 被测进程。
        timeout (int): 等待退出的秒数。
    """
    try:
        subprocess.run(
            taskkill_command(proc.pid),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        # taskkill 不可用（极简环境、被安全软件拦截）时至少收掉直接子进程，
        # 不要因为收尾工具本身缺失而把异常抛给上层。
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    proc.wait()
