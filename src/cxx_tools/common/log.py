# -*- coding: utf-8 -*-
"""工具输出与日志：前缀、``--quiet``、``--log-file`` 与结果行。

合并前只有 cxx-pkg 有这层实现（前缀硬编码为 ``[cxx-pkg]``）；现在提到公共
层，前缀与错误类型由各工具在启动时配置一次。audit / ci / standardize 仍直接
用 ``print`` 输出各自前缀，后续可逐步迁移到本模块。
"""

import os
import sys

from .errors import ConfigError


# 启动时由各工具配置：前缀（如 "[cxx-pkg]"）与日志路径错误使用的异常类型。
_PREFIX = ""
_ERROR_CLS = ConfigError
_QUIET = False
_LOG_STREAM = None


def configure(prefix, error_cls=None):
    """配置模块级前缀与错误类型。

    Args:
        prefix (str): 每行消息前缀，例如 ``[cxx-pkg]``。
        error_cls (type | None): 日志路径错误使用的异常类型；None 表示公共
            ``ConfigError``。
    """
    global _PREFIX, _ERROR_CLS
    _PREFIX = prefix
    _ERROR_CLS = error_cls or ConfigError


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
        _ERROR_CLS: 父目录或日志文件无法创建（路径错误，CLI 退出码 2）。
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
            raise _ERROR_CLS(
                "cannot create log directory %s: %s" % (parent, exc))
    try:
        _LOG_STREAM = open(absolute, "a", encoding="utf-8")
    except OSError as exc:
        raise _ERROR_CLS("cannot open log file %s: %s" % (absolute, exc))


def close_log_file():
    """关闭日志文件。"""
    global _LOG_STREAM
    if _LOG_STREAM is not None:
        try:
            _LOG_STREAM.close()
        finally:
            _LOG_STREAM = None


def write_log(text):
    """写入完整日志文件（不输出到控制台）。

    Args:
        text (str): 已格式化（含换行）的日志文本。
    """
    if _LOG_STREAM is not None:
        _LOG_STREAM.write(text)
        _LOG_STREAM.flush()


def write_stream(stream, text):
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
        message (str): 消息正文；函数自动加前缀。
    """
    text = "%s %s\n" % (_PREFIX, message)
    write_log(text)
    if _QUIET:
        return
    write_stream(sys.stdout, text)
    sys.stdout.flush()


def warn(message):
    """向标准错误写一条非致命警告。

    Args:
        message (str): 警告正文；函数自动加 ``WARNING:`` 前缀。
    """
    text = "%s WARNING: %s\n" % (_PREFIX, message)
    write_log(text)
    write_stream(sys.stderr, text)
    sys.stderr.flush()


def error(message):
    """向标准错误写一条致命错误，并记入 ``--log-file``。

    Args:
        message (str): 错误正文；函数自动加 ``ERROR:`` 前缀。
    """
    text = "%s ERROR: %s\n" % (_PREFIX, message)
    write_log(text)
    write_stream(sys.stderr, text)
    sys.stderr.flush()


def emit(text):
    """输出用户可读的结果行（``--list`` manifest、``--check-config`` 结论）。

    与 :func:`log` 的分工：结果不带前缀（表格需要对齐）、不受 ``--quiet``
    抑制，并同样写入 ``--log-file``——日志文件应包含完整结果。

    Args:
        text (str): 要输出的文本，需自带换行。
    """
    write_log(text)
    write_stream(sys.stdout, text)
    sys.stdout.flush()
