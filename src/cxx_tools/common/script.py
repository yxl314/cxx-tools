# -*- coding: utf-8 -*-
"""项目扩展脚本的统一执行器。

配置只提供 argv 数组，不提供 shell 字符串：脚本负责自己的文件发现、
工具选择和参数拼装，cxx_tools 只负责 cwd、环境、超时和退出码。这样扩展
能力不需要跟随每个格式化工具/CI 工具演进。
"""

import locale
import os
import signal
import subprocess

from .exit_codes import EXIT_COMMAND_MISSING


# 与 shell 的 timeout 退出码一致；调用方据此把超时和普通失败区分开。
EXIT_TIMEOUT = 124


def _decode(raw):
    """把子进程字节解码为文本。

    先按 UTF-8，失败后退回本机 locale；最后才宽松替换。和现有工具输出
    解码策略保持一致，坏字节不会让整轮门禁以 traceback 结束。

    Args:
        raw (bytes): 子进程输出。

    Returns:
        str: 解码后的文本。
    """
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        encoding = locale.getpreferredencoding(False) or "utf-8"
        try:
            return raw.decode(encoding, "replace")
        except (LookupError, UnicodeDecodeError):
            return raw.decode("utf-8", "replace")


def _kill_tree_windows(pid):
    """用 ``taskkill /T /F`` 清理 Windows 进程树。

    ``Popen.kill()`` 只结束直接子进程，脚本自己拉起的进程会残留成孤儿；
    ``CREATE_NEW_PROCESS_GROUP`` 启动的进程树用 taskkill 按 PID 递归结束。

    Args:
        pid (int): 进程 PID。

    Returns:
        bool: taskkill 成功返回 True；找不到或执行失败返回 False。
    """
    try:
        returncode = subprocess.call(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return returncode == 0


def _terminate(process):
    """终止脚本进程；POSIX 清理整个进程组，Windows 清理进程树。

    Args:
        process (subprocess.Popen): 正在运行的进程。
    """
    try:
        if os.name == "nt":
            if _kill_tree_windows(process.pid):
                return
            process.kill()
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass


def run_script(command, cwd, timeout_sec, env=None):
    """执行项目提供的脚本 argv。

    不经过 shell，因此命令和参数不会被二次解释；脚本自己负责平台差异。

    Args:
        command (list[str]): 脚本与参数；必须是非空 argv 列表。
        cwd (str): 工作目录。
        timeout_sec (int): 超时时间，必须大于 0。
        env (dict | None): 完整环境变量；None 表示继承当前进程。

    Returns:
        tuple: ``(退出码, stdout, stderr)``；无法启动为 127，超时为 124。

    Raises:
        ValueError: 命令不是非空 argv 列表，或超时不是正整数。
    """
    if not isinstance(command, (list, tuple)) or not command:
        raise ValueError("script command must be a non-empty argv list")
    if not isinstance(timeout_sec, int) or isinstance(timeout_sec, bool):
        raise ValueError("script timeout_sec must be a positive integer")
    if timeout_sec <= 0:
        raise ValueError("script timeout_sec must be positive")

    kwargs = {
        "cwd": cwd,
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        # 独立进程组让超时能终止脚本拉起的子进程树。
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if flags:
            kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True

    try:
        process = subprocess.Popen(list(command), **kwargs)
    except OSError as exc:
        return (EXIT_COMMAND_MISSING, "",
                "cannot execute {0}: {1}".format(command[0], exc))

    try:
        raw_stdout, raw_stderr = process.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        _terminate(process)
        try:
            raw_stdout, raw_stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            raw_stdout, raw_stderr = b"", b""
        message = "script timed out after {0}s".format(timeout_sec)
        stderr = _decode(raw_stderr)
        if stderr:
            stderr += "\n"
        return EXIT_TIMEOUT, _decode(raw_stdout), stderr + message

    return process.returncode, _decode(raw_stdout), _decode(raw_stderr)
