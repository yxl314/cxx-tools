# -*- coding: utf-8 -*-
"""命令执行、输出过滤、日志写入，以及命令/路径的显示格式化。"""

import os
import re
import shlex
import subprocess
import sys

from cxx_tools.common.exit_codes import EXIT_COMMAND_MISSING
from cxx_tools.common.paths import display_path, same_path
from cxx_tools.common.process import run_capture

from ..common import host


WARNING_RE = re.compile(r"\bwarning\b", re.IGNORECASE)
ERROR_RE = re.compile(r"\b(error|fatal|failed|failure)\b", re.IGNORECASE)
SKIP_RE = re.compile(r"\bskip(?:ped|ping)?\b", re.IGNORECASE)
WARNING_OR_ERROR_RE = re.compile(
    WARNING_RE.pattern + "|" + ERROR_RE.pattern, re.IGNORECASE)


def display_command(command):
    """把命令转换为可显示的文本。

    Args:
        command (str | tuple): shell 命令字符串或 argv。

    Returns:
        str: 可读的命令文本。
    """
    if isinstance(command, str):
        return command
    parts = [str(part) for part in command]
    if host.is_windows():
        # Windows 习惯用双引号：反斜杠是路径分隔符，POSIX 的 shlex.quote
        # 会把 C:\path\with space 显示成 'C:\path\with space'，和实际
        # 传给 CreateProcess 的命令行不一致。
        return subprocess.list2cmdline(parts)
    return " ".join(shlex.quote(part) for part in parts)


def _filter_build_output(text, mode):
    """按构建输出模式筛选警告和错误行。

    Args:
        text (str): 完整命令输出。
        mode (str): ``all``、``warnings`` 或 ``errors``。

    Returns:
        str: 过滤后的文本。
    """
    if mode == "all":
        return text
    pattern = ERROR_RE if mode == "errors" else WARNING_OR_ERROR_RE
    return "\n".join(line for line in text.splitlines() if pattern.search(line))


def _filter_test_output(text, mode):
    """按测试输出模式筛选跳过行。

    Args:
        text (str): 完整命令输出。
        mode (str): ``all``、``skipped`` 或 ``failures``。

    Returns:
        str: 过滤后的文本。
    """
    if mode == "all":
        return text
    if mode == "failures":
        return ""
    return "\n".join(line for line in text.splitlines() if SKIP_RE.search(line))


def _write_log(log_dir, log_name, command, cwd, output, returncode):
    """把完整命令输出写入日志文件。

    Args:
        log_dir (str | None): 日志目录；未配置时为 None。
        log_name (str | None): 日志文件名，不含扩展名；未配置时为 None。
        command (str | tuple): 实际执行命令。
        cwd (str): 工作目录。
        output (str): 完整输出。
        returncode (int): 命令退出码。

    Returns:
        str | None: 日志路径；未配置日志时返回 None。
    """
    if not log_dir or not log_name:
        return None
    # 日志行尾统一成 \n：Windows 的子进程输出常是 \r\n，与头部的 \n 混排
    # 会让同一个日志文件一半 CRLF 一半 LF。行尾归一与解码分开做，终端上
    # 仍按解码后的原样显示。
    text = output.replace("\r\n", "\n").replace("\r", "\n")
    try:
        os.makedirs(log_dir, exist_ok=True)
        path = os.path.join(log_dir, log_name + ".log")
        # newline="" 不再做平台翻译：文本已经是统一的 LF。
        with open(path, "w", encoding="utf-8", newline="") as stream:
            stream.write("# 命令: %s\n" % display_command(command))
            stream.write("# 目录: %s\n" % cwd)
            stream.write("# 退出码: %s\n\n" % returncode)
            stream.write(text)
        return path
    except OSError as exc:
        # 日志写失败不能让命令结果看起来"正常但没日志"；至少给出可见警告。
        sys.stderr.write(
            "[warn] cannot write log {0}: {1}\n".format(
                os.path.join(log_dir, log_name + ".log"), exc))
        return None


def run_command(command, cwd, env, stage, root, mode="all",
                log_dir=None, log_name=None, fail_on_no_tests=False):
    """执行一个命令并按配置过滤输出。

    完整输出总会写入日志，失败时总会显示完整输出，避免静默模式隐藏错误。

    Args:
        command (str | tuple): 字符串 shell 命令或 argv 列表。
        cwd (str): 工作目录。
        env (dict): 环境变量。
        stage (str): 阶段名，用于日志前缀。
        root (str): 项目根目录。
        mode (str): 输出过滤模式。
        log_dir (str | None): 完整日志目录。
        log_name (str | None): 日志文件名。
        fail_on_no_tests (bool): ctest 成功退出但明确报告没有测试时是否
            记为失败。ctest 在零测试时返回 0，不能据此宣称测试通过。

    Returns:
        bool: 命令返回 0 时返回 True。
    """
    line = display_command(command)
    note = ""
    if not same_path(os.path.abspath(cwd), os.path.abspath(root)):
        note = ' (cwd={0})'.format(display_path(cwd, root))
    try:
        returncode, output = run_capture(command, cwd=cwd, env=env)
    except OSError as exc:
        output = "cannot execute: %s\n" % exc
        returncode = EXIT_COMMAND_MISSING

    log_path = _write_log(
        log_dir, log_name, command, cwd, output, returncode)
    failed = returncode != 0
    no_tests = (fail_on_no_tests and not failed
                and "No tests were found" in output)
    if no_tests:
        print('[{0}] ctest reported no tests; treating the test stage as '
              'failed'.format(stage))
        failed = True
    if stage == "test":
        visible = output if failed else _filter_test_output(output, mode)
    else:
        visible = output if failed else _filter_build_output(output, mode)
    visible = visible.strip("\n")
    if visible or failed:
        print('[{0}] {1}{2}'.format(stage, line, note))
        if visible:
            print(visible)
    if failed:
        print('[{0}] command failed with exit code {1}'.format(stage, returncode))
        if log_path:
            print('[{0}] log: {1}'.format(stage, log_path))
    return not failed
