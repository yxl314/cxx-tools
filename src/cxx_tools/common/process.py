# -*- coding: utf-8 -*-
"""外部进程执行层：一次性命令、脚本与超时/中断收尾。

上层只关心 :class:`CommandResult` 与 :func:`run_capture` / :func:`run_script`
的返回值，不必重复处理超时、进程树收尾与输出编码。平台差异（Shell 包装、
进程组、taskkill）由 :mod:`cxx_tools.common.host` 提供；解码策略也集中在
host 层。

四个工具共用这一份实现：audit 的 ``run_command`` / ``run_shell_command``、
pkg 的 ``run``、ci 的 ``run_capture`` 与 hooks/扩展的 ``run_script`` 都落到
这里。
"""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime

from . import host
from .exit_codes import (EXIT_CANNOT_EXECUTE,
                         EXIT_COMMAND_MISSING,
                         EXIT_TIMEOUT)



@dataclass
class CommandResult:
    """子进程执行结果。

    Attributes:
        command (list[str]): 实际执行的命令。
        returncode (int): 返回码。
        stdout (str): 标准输出。
        stderr (str): 标准错误。
        duration_sec (float): 执行耗时。
    """

    command: list[str]
    returncode: int
    stdout: str
    stderr: str
    duration_sec: float

    @property
    def output(self) -> str:
        """返回合并后的命令输出。

        Returns:
            str: stdout 与 stderr 合并后的文本，去除首尾空白。
        """
        return (self.stdout + (("\n" if self.stdout and self.stderr else "")
                               + self.stderr)).strip()

    @property
    def ok(self) -> bool:
        """返回命令是否成功。

        Returns:
            bool: 返回码为 0 时返回 True。
        """
        return self.returncode == 0


def which(name: str) -> str | None:
    """在 PATH 中查找可执行文件。

    Args:
        name (str): 命令名或绝对路径。

    Returns:
        str | None: 找到的可执行文件路径；找不到时为 None。
    """
    return shutil.which(name)


def _is_utf8_codec(encoding: str) -> bool:
    """判断编码名是否等价于 UTF-8（含 ``cp65001``、``UTF-8`` 等别名）。

    Args:
        encoding (str): 编码名。

    Returns:
        bool: 与 UTF-8 等价时返回 True；编码名非法时返回 False。
    """
    try:
        return codecs.lookup(encoding).name == "utf-8"
    except (LookupError, TypeError):
        return False


def _normalize_newlines(text: str) -> str:
    """恢复 subprocess ``text=True`` 时的通用换行归一化。

    ``\r\n`` 与孤立的 ``\r`` 都归一为 ``\n``。``run_command`` 现在自己解码
    字节，这一步必须显式做，否则输出会从旧的 ``\n`` 行尾变成保留 ``\r``。

    Args:
        text (str): 解码后的文本。

    Returns:
        str: 换行归一化后的文本。
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _execute(
    command: list[str] | str,
    shell: bool,
    cwd: Path | None,
    env: dict[str, str] | None,
    timeout: int | None,
    log_path: Path | None,
) -> CommandResult:
    """执行一条命令并收集输出（:func:`run_command` 的公共实现）。

    Args:
        command (list[str] | str): 命令及参数；``str`` 配合 ``shell=True`` 使用。
        shell (bool): 是否交给平台 shell 执行。
        cwd (Path | None): 工作目录。
        env (dict[str, str] | None): 额外环境变量。
        timeout (int | None): 超时秒数。
        log_path (Path | None): 可选命令日志路径。

    Returns:
        CommandResult: 执行结果；超时返回码为 124。
    """
    display = command if isinstance(command, str) else " ".join(command)
    recorded = command if isinstance(command, list) else [command]
    merged_env = host.merge_env(os.environ, env or {})
    started = datetime.now()
    try:
        proc = subprocess.run(
            command,
            shell=shell,
            cwd=str(cwd) if cwd else None,
            env=merged_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        result = CommandResult(
            recorded, proc.returncode,
            _normalize_newlines(host.decode_output(proc.stdout or b"")),
            _normalize_newlines(host.decode_output(proc.stderr or b"")),
            (datetime.now() - started).total_seconds())
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        err = exc.stderr or b""
        if isinstance(out, bytes):
            out = host.decode_output(out)
        if isinstance(err, bytes):
            err = host.decode_output(err)
        result = CommandResult(
            recorded, EXIT_TIMEOUT,
            _normalize_newlines(out),
            _normalize_newlines(err + "\n[timeout]").strip(),
            (datetime.now() - started).total_seconds())
    except FileNotFoundError as exc:
        result = CommandResult(
            recorded, EXIT_COMMAND_MISSING, "",
            "[command not found] {0}".format(exc.filename or display),
            (datetime.now() - started).total_seconds())
    except OSError as exc:
        # 权限不足（EACCES）、路径里有 NUL（ValueError 之外的 ENOTDIR）等
        # 同样属于"这条命令跑不起来"，不是"检查发现代码有问题"。
        result = CommandResult(
            recorded, EXIT_CANNOT_EXECUTE, "",
            "[cannot execute] {0}".format(exc),
            (datetime.now() - started).total_seconds())
    if log_path is not None:
        os.makedirs(str(log_path.parent), exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write("$ " + display + "\n")
            fh.write(result.output + "\n")
            fh.write("[exit={0}]\n\n".format(result.returncode))
    return result


def run_command(
    command: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
    log_path: Path | None = None,
) -> CommandResult:
    """执行子进程并收集 stdout/stderr。

    Args:
        command (list[str]): 命令及参数。
        cwd (Path | None): 工作目录。
        env (dict[str, str] | None): 额外环境变量。
        timeout (int | None): 超时秒数。
        log_path (Path | None): 可选命令日志路径。

    Returns:
        CommandResult: 执行结果；超时返回码为 124。
    """
    return _execute(command, False, cwd, env, timeout, log_path)


def run_shell_command(
    script: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
    log_path: Path | None = None,
) -> CommandResult:
    """用平台 shell 执行一条命令（hook 用）。

    POSIX 走 ``/bin/sh -c`` 的 list 形式；Windows 走 ``shell=True`` 的字符串
    形式，保证带引号的命令与程序路径不被 list2cmdline 转义坏。

    Args:
        script (str): shell 命令文本。
        cwd (Path | None): 工作目录。
        env (dict[str, str] | None): 额外环境变量。
        timeout (int | None): 超时秒数。
        log_path (Path | None): 可选命令日志路径。

    Returns:
        CommandResult: 执行结果；超时返回码为 124。
    """
    command, shell = host.shell_invocation(script)
    return _execute(command, shell, cwd, env, timeout, log_path)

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
            host.taskkill_command(pid),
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
        stderr = host.decode_output(raw_stderr)
        if stderr:
            stderr += "\n"
        return EXIT_TIMEOUT, host.decode_output(raw_stdout), stderr + message

    return process.returncode, host.decode_output(raw_stdout), host.decode_output(raw_stderr)

def _split_windows_args(text):
    """按 Windows 命令行规则拆分参数文本。

    与 POSIX shell 的根本差别：反斜杠是普通路径字符，不是转义符。按
    CommandLineToArgvW 的核心规则处理连续反斜杠与双引号：连续 2n 个反斜杠
    后面跟双引号时输出 n 个反斜杠并把引号当定界符；2n+1 个时输出 n 个
    反斜杠加一个字面量引号。双引号内允许空格，引号本身不进入参数。

    Args:
        text (str): 用户填写的命令行参数文本。

    Returns:
        list[str]: 拆分后的参数列表。
    """
    tokens = []
    current = []
    quoted = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == '"':
            quoted = not quoted
            index += 1
            continue
        if char == "\\":
            start = index
            while index < length and text[index] == "\\":
                index += 1
            count = index - start
            if index < length and text[index] == '"':
                current.append("\\" * (count // 2))
                if count % 2:
                    # 奇数个反斜杠 + 引号：引号是字面量，不切换引号状态。
                    current.append('"')
                else:
                    quoted = not quoted
                index += 1
            else:
                current.append("\\" * count)
            continue
        if char.isspace() and not quoted:
            if current:
                tokens.append("".join(current))
                current = []
            index += 1
            continue
        current.append(char)
        index += 1
    if current:
        tokens.append("".join(current))
    return tokens

def split_args(text):
    """按宿主平台规则拆分配置里的命令行参数文本。

    POSIX 上参数文本是 shell 语义（``shlex.split``）；Windows 上反斜杠是
    路径分隔符，用 POSIX 规则会把 ``C:\\Qt\\6.12\\msvc`` 静默改成
    ``C:Qt6.12msvc``，因此改用保留反斜杠的引号感知拆分。引号不配对等无法
    拆分时退回空白分词：参数内容原样透传，避免一个笔误让打包直接失败。

    Args:
        text (str): 以空白分隔的命令行参数文本（``cmake_args`` 等）。

    Returns:
        list[str]: 拆分后的参数列表；空文本返回空列表。
    """
    text = (text or "").strip()
    if not text:
        return []
    try:
        if host.is_windows():
            return _split_windows_args(text)
        return shlex.split(text)
    except ValueError:
        return text.split()


def run_capture(command, cwd=None, env=None):
    """执行命令并返回 ``(返回码, 合并后的输出)``。

    stdout 与 stderr 合并，保持与终端一致的输出顺序。解码交给 host 层
    （UTF-8 优先，Windows 回退本机编码）；被打断时先收掉子进程再抛，避免
    构建进程继续往即将删除的工作目录写文件。

    Args:
        command (list[str] | str): argv 列表，或交给 shell 的命令字符串。
        cwd (str | None): 工作目录。
        env (dict | None): 完整环境变量；None 表示继承当前进程。

    Returns:
        tuple[int, str]: 返回码与合并输出文本。

    Raises:
        OSError: 可执行文件不存在或无法启动（由调用方转成各自的错误类型）。
    """
    process = subprocess.Popen(
        command, cwd=cwd, env=env, shell=isinstance(command, str),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        raw_output, _ = process.communicate()
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.communicate()
        raise
    return process.returncode, host.decode_output(raw_output or b"")
