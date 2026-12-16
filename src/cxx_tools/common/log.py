# -*- coding: utf-8 -*-
"""工具输出与日志：前缀、``--quiet``、``--log-file`` 与结果行。

前缀由使用方在启动时通过 :func:`configure` 配置一次；需要统一前缀、
``--quiet`` 或 ``--log-file`` 的调用方接入本模块。日志文件路径错误统一抛
:class:`ConfigError`（不再有可注入的错误类型）。
"""

import os
import sys

from .errors import ConfigError


# 启动时由各工具配置消息前缀（如 "[cxx-pkg]"）。
_PREFIX = ""
_QUIET = False
_LOG_STREAM = None


def configure(prefix):
    """配置模块级消息前缀。

    Args:
        prefix (str): 每行消息前缀，例如 ``[cxx-pkg]``。
    """
    global _PREFIX
    _PREFIX = prefix


def is_quiet():
    """返回是否处于 ``--quiet`` 模式。

    Returns:
        bool: 静默模式返回 True。
    """
    return _QUIET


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
    """关闭日志文件。

    ``close()`` 会先刷缓冲，磁盘满/管道断开时可能抛 ``OSError``。收尾阶段的
    写日志失败不能覆盖工具已经得出的结论（否则 ``--log-file`` 写失败会以
    traceback 结束），这里把异常降级成 stderr 警告。
    """
    global _LOG_STREAM
    stream = _LOG_STREAM
    _LOG_STREAM = None
    if stream is None:
        return
    try:
        stream.close()
    except (OSError, ValueError) as exc:
        write_stream(sys.stderr,
                     "%s WARNING: cannot close log file: %s\n"
                     % (_PREFIX, exc))


def write_log(text):
    """写入完整日志文件（不输出到控制台）。

    写失败（磁盘满、日志文件被外部删除/截断等）不能让工具以 traceback 收场：
    关掉坏掉的流、向 stderr 报一次原因，之后只输出到控制台。

    Args:
        text (str): 已格式化（含换行）的日志文本。
    """
    global _LOG_STREAM
    stream = _LOG_STREAM
    if stream is None:
        return
    try:
        stream.write(text)
        stream.flush()
    except (OSError, ValueError) as exc:
        _LOG_STREAM = None
        try:
            stream.close()
        except (OSError, ValueError):
            pass
        write_stream(sys.stderr,
                     "%s WARNING: cannot write log file, file logging "
                     "disabled: %s\n" % (_PREFIX, exc))


def _discard_broken_stream(stream):
    """下游管道已关闭时把标准流重定向到空设备。

    ``write``/``flush`` 抛 ``BrokenPipeError`` 后，解释器退出时还会再刷新一次
    并打印 ``Exception ignored``；把底层 fd 换成 ``os.devnull`` 可以彻底静音。
    测试或非文件流（``StringIO``）没有 ``fileno``，直接忽略。

    Args:
        stream: 已断开的标准流。
    """
    try:
        descriptor = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, descriptor)
        finally:
            os.close(devnull)
    except OSError:
        pass


def _flush(stream):
    """刷新标准流；下游提前关闭或流已关闭时静默。

    调度器（``| head``、``| grep -q``）提前退出是正常场景，刷新失败不能让
    工具以 traceback 收场。

    Args:
        stream: 标准输出或标准错误。
    """
    try:
        stream.flush()
    except BrokenPipeError:
        _discard_broken_stream(stream)
    except ValueError:
        # 流已被关闭：输出层不再写，也不需要报错。
        pass


def write_stream(stream, text):
    """向文本流写一段文本，控制台编码无法表示时降级为转义输出。

    非 UTF-8 locale 下标准流的编码可能是 ASCII；输出含非 ASCII 的路径
    （工作目录、项目名）时 ``write()`` 会抛 ``UnicodeEncodeError``，整个
    工具带着 traceback 崩溃。工具输出不应因为终端编码而失败，无法编码的
    字符用反斜杠转义写出。下游提前关闭（``| head``、``| grep -q``）同样
    容忍：``BrokenPipeError`` 是管道正常关闭场景，不是工具错误。

    Args:
        stream (io.TextIOBase): 标准输出或标准错误。
        text (str): 待写入的文本。
    """
    try:
        stream.write(text)
    except BrokenPipeError:
        _discard_broken_stream(stream)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        try:
            stream.write(
                text.encode(encoding, "backslashreplace").decode(encoding))
        except BrokenPipeError:
            _discard_broken_stream(stream)


def _write(message, label, stream, honor_quiet):
    """写一行带前缀的消息：完整日志 + 控制台（普通消息受 ``--quiet`` 抑制）。

    Args:
        message (str): 消息正文。
        label (str): 级别标签，例如 ``WARNING: ``；空串表示普通消息。
        stream: 目标标准流（stdout 或 stderr）。
        honor_quiet (bool): 为 True 时静默模式下不写控制台。
    """
    text = "%s %s%s\n" % (_PREFIX, label, message)
    write_log(text)
    if honor_quiet and _QUIET:
        return
    write_stream(stream, text)
    _flush(stream)


def log(message):
    """向标准输出写一条普通工具消息。

    Args:
        message (str): 消息正文；函数自动加前缀。
    """
    _write(message, "", sys.stdout, True)


def warn(message):
    """向标准错误写一条非致命警告。

    Args:
        message (str): 警告正文；函数自动加 ``WARNING:`` 前缀。
    """
    _write(message, "WARNING: ", sys.stderr, False)


def error(message):
    """向标准错误写一条致命错误，并记入 ``--log-file``。

    Args:
        message (str): 错误正文；函数自动加 ``ERROR:`` 前缀。
    """
    _write(message, "ERROR: ", sys.stderr, False)


def emit(text):
    """输出用户可读的结果行（``--list`` manifest、``--check-config`` 结论）。

    与 :func:`log` 的分工：结果不带前缀（表格需要对齐）、不受 ``--quiet``
    抑制，并同样写入 ``--log-file``——日志文件应包含完整结果。

    Args:
        text (str): 要输出的文本，需自带换行。
    """
    write_log(text)
    write_stream(sys.stdout, text)
    _flush(sys.stdout)
