# -*- coding: utf-8 -*-
"""一次性子进程：执行外部命令、超时与退出码约定。

上层只认 CommandResult，不必关心超时后要不要 terminate、非 UTF-8 输出
怎么解码。需要启动并等待长运行程序（含 hook、进程组收尾）的流程在
:mod:`cxx_tools.audit.checks.lifecycle`，那里直接用 subprocess.Popen。

Windows 上的 hook 必须走 :func:`run_shell_command` 的字符串 + ``shell=True``
路径（见 :func:`cxx_tools.common.host.shell_invocation`），list 形式会被 list2cmdline
把内层引号转义坏。
"""

from __future__ import annotations

import codecs
import locale
import os
import shutil
import subprocess
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime

from ..common import host
from .paths import ensure_dir


EXIT_TIMEOUT = 124

EXIT_COMMAND_MISSING = 127

EXIT_CANNOT_EXECUTE = 126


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


def _decode_output(raw: bytes) -> str:
    """把外部工具输出解码成文本。

    外部工具的 stderr 不保证是 UTF-8（本地化诊断、混进二进制片段）：

    1. 先按 UTF-8 严格解码；
    2. Windows 上再按系统首选编码（中文 Windows 常见 cp936/GBK）做**逐行**
       回退：只有"坏字节占多数"的行才按本地编码解，合法 UTF-8 中文 + 个别
       坏字节只把坏字节换成替换符；避免整缓冲区二选一把合法中文连带解坏；
    3. 其余情况保持原来的 UTF-8 + replace。

    POSIX 上不启回退，行为与改动前逐字节一致。

    Args:
        raw (bytes): 子进程原始输出。

    Returns:
        str: 解码后的文本，无法解码的字节用替换字符标记。
    """
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if host.is_windows():
        encoding = locale.getpreferredencoding(False) or "utf-8"
        if not _is_utf8_codec(encoding):
            return _decode_lines_with_fallback(raw, encoding)
    return raw.decode("utf-8", "replace")


def _decode_lines_with_fallback(raw: bytes, encoding: str) -> str:
    """按行选择解码方式：整行本地编码，或 UTF-8 + 局部替换。

    逐行判断而不是整缓冲区二选一：一行 GBK 诊断的坏字节占绝对多数，按本地
    编码解；一行以 UTF-8 为主、偶发坏字节时只替换坏字节。换行符 0x0A 不会
    出现在 GBK 双字节字符里，按 ``b"\\n"`` 切行是安全的。

    Args:
        raw (bytes): 子进程原始输出。
        encoding (str): 系统首选编码（非 UTF-8）。

    Returns:
        str: 解码后的文本。
    """
    return "\n".join(
        _decode_line(line, encoding) for line in raw.split(b"\n"))


def _decode_line(line: bytes, encoding: str) -> str:
    """解码单行输出：坏字节占多数时按本地编码，否则 UTF-8 局部替换。

    判定用两个信号，避免把"UTF-8 中文 + 个别坏字节"整行解坏：

    * 坏字节占非 ASCII 字节的比例（GBK 诊断通常远高于 UTF-8 局部损坏）；
    * 本地编码解出的非 ASCII 字符是否几乎全是汉字，而 UTF-8 候选里反而是
      生僻符号/欧文——GBK 字节里偶然拼出的合法 UTF-8 序列会落在这些区间。

    两种信号都不满足时保守地保留 UTF-8 + replace，即改动前的行为。
    """
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:
        pass
    text = line.decode("utf-8", "surrogateescape")
    invalid = 0
    valid = 0
    for char in text:
        code = ord(char)
        if 0xDC80 <= code <= 0xDCFF:
            invalid += 1
        elif code > 0x7F:
            valid += len(char.encode("utf-8"))
    fallback = None
    if invalid:
        try:
            fallback = line.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            fallback = None
    if fallback is None:
        return line.decode("utf-8", "replace")
    total = invalid + valid
    if total and invalid / float(total) >= 0.3:
        return fallback
    utf8_text = line.decode("utf-8", "replace")
    if _cjk_ratio(fallback) >= 0.8 and _cjk_ratio(utf8_text) < 0.5:
        return fallback
    return utf8_text


def _cjk_ratio(text: str) -> float:
    """返回文本中非 ASCII 字符里汉字（含 CJK 统一表意文字）的占比。

    Args:
        text (str): 解码后的文本。

    Returns:
        float: 汉字占比；没有非 ASCII 字符时返回 1.0。
    """
    non_ascii = 0
    cjk = 0
    for char in text:
        code = ord(char)
        if code > 0x7F:
            non_ascii += 1
            if 0x4E00 <= code <= 0x9FFF:
                cjk += 1
    if not non_ascii:
        return 1.0
    return cjk / float(non_ascii)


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
            _normalize_newlines(_decode_output(proc.stdout or b"")),
            _normalize_newlines(_decode_output(proc.stderr or b"")),
            (datetime.now() - started).total_seconds())
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        err = exc.stderr or b""
        if isinstance(out, bytes):
            out = _decode_output(out)
        if isinstance(err, bytes):
            err = _decode_output(err)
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
        ensure_dir(log_path.parent)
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
