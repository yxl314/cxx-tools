# -*- coding: utf-8 -*-
"""子进程、日志与结果输出的内部实现，不属于公开 API。"""

import os
import shlex
import subprocess
import sys

from ...common import host
from ..errors import ConfigError, PackError


_QUIET = False
_LOG_STREAM = None


def set_quiet(value):
    """设置是否静默普通日志和子进程输出。

    Args:
        value (bool): 为 True 时只保留警告和错误。
    """
    global _QUIET
    _QUIET = bool(value)


def set_log_file(path):
    """把完整日志写入文件。

    Args:
        path (str): 日志文件路径；空值表示关闭文件日志。

    Raises:
        ConfigError: 父目录或日志文件无法创建（路径错误，CLI 退出码 2）。
    """
    global _LOG_STREAM
    close_log_file()
    if not path:
        return
    absolute = os.path.abspath(path)
    parent = os.path.dirname(absolute)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise ConfigError(
                "cannot create log directory %s: %s" % (parent, exc))
    try:
        _LOG_STREAM = open(absolute, "a", encoding="utf-8")
    except OSError as exc:
        raise ConfigError("cannot open log file %s: %s" % (absolute, exc))


def close_log_file():
    """关闭日志文件。"""
    global _LOG_STREAM
    if _LOG_STREAM is not None:
        try:
            _LOG_STREAM.close()
        finally:
            _LOG_STREAM = None


def _write_log(text):
    """写入完整日志文件。

    Args:
        text (str): 已格式化（含换行）的日志文本。
    """
    if _LOG_STREAM is not None:
        _LOG_STREAM.write(text)
        _LOG_STREAM.flush()


def _write(stream, text):
    """向文本流写一段文本，控制台编码无法表示时降级为转义输出。

    非 UTF-8 locale 下标准流的编码可能是 ASCII；输出含非 ASCII 的路径
    （工作目录、项目名）时 ``write()`` 会抛 ``UnicodeEncodeError``，整个
    工具带着 traceback 崩溃。工具输出不应因为终端编码而失败，无法编码的
    字符用反斜杠转义写出。

    Args:
        stream (io.TextIOBase): 标准输出或标准错误。
        text (str): 待写入的文本。
    """
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        stream.write(text.encode(encoding, "backslashreplace").decode(encoding))


def log(message):
    """向标准输出写一条普通工具消息。

    Args:
        message (str): 消息正文；函数自动加 ``[cxx-pkg]`` 前缀。
    """
    text = "[cxx-pkg] %s\n" % message
    _write_log(text)
    if _QUIET:
        return
    _write(sys.stdout, text)
    sys.stdout.flush()


def warn(message):
    """向标准错误写一条非致命警告。

    Args:
        message (str): 警告正文；函数自动加 ``[cxx-pkg] WARNING:`` 前缀。
    """
    text = "[cxx-pkg] WARNING: %s\n" % message
    _write_log(text)
    _write(sys.stderr, text)
    sys.stderr.flush()


def error(message):
    """向标准错误写一条致命错误，并记入 ``--log-file``。

    Args:
        message (str): 错误正文；函数自动加 ``[cxx-pkg] ERROR:`` 前缀。
    """
    text = "[cxx-pkg] ERROR: %s\n" % message
    _write_log(text)
    _write(sys.stderr, text)
    sys.stderr.flush()


def emit(text):
    """输出用户可读的结果行（``--list`` manifest、``--check-config`` 结论）。

    与 :func:`log` 的分工：结果不带 ``[cxx-pkg]`` 前缀（表格需要对齐）、不受
    ``--quiet`` 抑制，并同样写入 ``--log-file``——日志文件应包含完整结果。

    Args:
        text (str): 要输出的文本，需自带换行。
    """
    _write_log(text)
    _write(sys.stdout, text)
    sys.stdout.flush()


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


def run(command, cwd=None, env=None, check=True):
    """运行子进程并输出合并后的 stdout/stderr。

    Args:
        command (list[str]): 要执行的命令及参数。
        cwd (str): 子进程工作目录。
        env (dict): 需要覆盖的环境变量。
        check (bool): 非零返回码是否抛出异常。

    Returns:
        tuple[int, str]: 返回码和合并后的输出文本。

    Raises:
        PackError: 无法启动子进程，或返回码非零且 check=True。
    """
    if not _QUIET:
        log("run: %s" % " ".join(command))
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    try:
        process = subprocess.Popen(
            command, cwd=cwd, env=merged_env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError as exc:
        _write_log("cannot execute %s: %s\n" % (command[0], exc))
        raise PackError("cannot execute %s: %s" % (command[0], exc))
    # 不用 universal_newlines：它按 locale 编码解码，C/POSIX locale 下遇到
    # 非 ASCII 输出会抛 UnicodeDecodeError。统一先收字节再按 UTF-8 宽容解码。
    try:
        raw_output, _ = process.communicate()
    except BaseException:
        # 被打断时不能让构建子进程继续往即将删除的工作目录里写。
        if process.poll() is None:
            process.kill()
            process.communicate()
        raise
    output = (raw_output or b"").decode("utf-8", "replace")
    if output:
        _write_log(output)
        if not output.endswith("\n"):
            _write_log("\n")
    if output and not _QUIET:
        for line in output.splitlines():
            if line.strip():
                _write(sys.stdout, "    %s\n" % line)
        sys.stdout.flush()
    if check and process.returncode != 0:
        _write_log("command failed (%s): %s\n" % (
            process.returncode, " ".join(command)))
        raise PackError("command failed (%s): %s" % (
            process.returncode, " ".join(command)))
    return process.returncode, output
