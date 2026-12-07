# -*- coding: utf-8 -*-
"""命令执行、输出过滤、日志写入，以及命令/路径的显示格式化。"""

import os
import re
import shlex
import subprocess
import sys
import tempfile
from shutil import which

from cxx_tools.common.exit_codes import EXIT_COMMAND_MISSING
from cxx_tools.common.paths import (display_path, is_absolute_path,
                                    is_within, same_path)
from cxx_tools.common.process import run_capture, run_script

from ..common import host
from .env import get_env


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


def _is_link(path):
    """判断路径是否为符号链接（含 Windows 的 junction/reparse point）。

    Args:
        path (str): 待检查路径。

    Returns:
        bool: 是链接时返回 True；路径不存在时返回 False。
    """
    try:
        if os.path.islink(path):
            return True
    except OSError:
        return False
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            if isjunction(path):
                return True
        except OSError:
            pass
    try:
        stat_result = os.lstat(path)
    except OSError:
        return False
    # Windows junction 在旧版本 Python 上 islink() 可能为 False；reparse tag
    # 非 0 说明这个目录项本身是重解析点，写入会跟随到别处。
    return bool(getattr(stat_result, "st_reparse_tag", 0))


def _log_target_problem(log_dir, path, root):
    """检查日志写入目标是否会跟随链接写到项目外。

    日志文件与目录都可能被提交成符号链接（POSIX）或 junction（Windows）：
    ``ci-logs/configure.log -> ~/.bashrc`` 或 ``ci-logs -> /tmp/x`` 会让日志
    写到链接目标（CI3-7）。这里拒绝跟随：文件本身是链接一律拒绝；目录链接
    只有解析后仍在项目根内才允许（例如 ``ci-logs -> build/logs``）。

    Args:
        log_dir (str): 日志目录。
        path (str): 完整日志文件路径。
        root (str | None): 项目根；None 表示调用方未提供边界（保守拒绝链接）。

    Returns:
        str | None: 拒绝原因；可以安全写入时返回 None。
    """
    if _is_link(path):
        return "log file is a symbolic link"
    if _is_link(log_dir) and not root:
        return "log directory is a symbolic link"
    if not root:
        return None
    try:
        root_real = os.path.realpath(root)
        dir_real = os.path.realpath(log_dir)
        file_real = os.path.realpath(path)
    except OSError as exc:
        return "cannot resolve log path: {0}".format(exc)
    if not is_within(root_real, dir_real):
        return "log directory resolves outside project root: {0}".format(
            dir_real)
    if not is_within(root_real, file_real):
        return "log file resolves outside project root: {0}".format(file_real)
    return None


def write_command_log(log_dir, log_name, command_text, cwd, output,
                      returncode, stderr="", root=None):
    """把完整命令输出写入日志文件。

    阶段命令（:mod:`cxx_tools.ci.stages`）与 post hook 的日志格式相同：头部
    三行（命令/目录/退出码）+ 完整输出。两处各写一份时，行尾归一或头部字段
    迟早会不一致，因此只有这一份实现。

    写入前做链接边界检查（CI3-7）：不跟随日志文件/日志目录的符号链接写到
    项目之外；写入走"同目录临时文件 + ``os.replace``"，即使检查之后目标被
    换成链接，替换的也是链接本身而不是它的目标。

    Args:
        log_dir (str | None): 日志目录；未配置时为 None。
        log_name (str | None): 日志文件名，不含扩展名；未配置时为 None。
        command_text (str): 已经格式化好的命令文本。
        cwd (str): 工作目录。
        output (str): 完整输出（stdout）。
        returncode (int): 命令退出码。
        stderr (str): 标准错误；非空时追加到日志末尾。
        root (str | None): 项目根，用于日志路径的边界校验；None 表示不做
            根内校验（仍拒绝文件链接）。

    Returns:
        str | None: 日志路径；未配置日志、写入被拒或失败时返回 None。
    """
    if not log_dir or not log_name:
        return None
    path = os.path.join(log_dir, log_name + ".log")
    text = "# 命令: {0}\n# 目录: {1}\n# 退出码: {2}\n\n{3}".format(
        command_text, cwd, returncode, output)
    if stderr:
        text += "\n[stderr]\n" + stderr
    # 日志行尾统一成 \n：Windows 的子进程输出常是 \r\n，与头部的 \n 混排
    # 会让同一个日志文件一半 CRLF 一半 LF。行尾归一与解码分开做，终端上
    # 仍按解码后的原样显示。
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError as exc:
        # 日志写失败不能让命令结果看起来"正常但没日志"；至少给出可见警告。
        sys.stderr.write(
            "[warn] cannot write log {0}: {1}\n".format(path, exc))
        return None
    problem = _log_target_problem(log_dir, path, root)
    if problem is not None:
        sys.stderr.write(
            "[warn] refusing to write log {0}: {1}\n".format(path, problem))
        return None
    temp_path = None
    try:
        handle, temp_path = tempfile.mkstemp(
            prefix=".{0}.".format(log_name), suffix=".tmp", dir=log_dir)
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
        # os.replace 替换目录项本身：即使 path 在此期间被换成链接，被替换的
        # 也只是链接，不会写到它的目标。
        os.replace(temp_path, path)
        return path
    except OSError as exc:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        sys.stderr.write(
            "[warn] cannot write log {0}: {1}\n".format(path, exc))
        return None


def _resolved_command(command, env):
    """Windows 上按即将执行的环境把裸命令名解析为绝对路径。

    POSIX 的 ``execvp`` 用子进程环境里的 PATH 查找命令；Windows 的
    ``CreateProcess`` 只在**调用方进程**的 PATH 里查找，不读传给子进程的
    环境块。``[env] PATH`` 提供的工具会因此出现"预检 ok、执行 127"的
    不一致；先按合并后的 PATH 解析成绝对路径，预检与执行就使用同一份解析
    结果。找不到时保持原样，由执行层按原语义报告。

    Args:
        command (str | tuple): 单个命令；shell 字符串原样返回。
        env (dict): 即将传给子进程的环境变量。

    Returns:
        str | tuple: 解析后的命令。
    """
    if not host.is_windows() or isinstance(command, str) or not command:
        return command
    name = command[0]
    # 绝对路径、驱动盘路径或任何带分隔符的写法都按原样交给执行层。
    if not name or "/" in name or "\\" in name:
        return command
    search_path = get_env(env, "PATH") if env is not None else None
    found = which(name, path=search_path)
    if found is None:
        return command
    return tuple([found] + list(command[1:]))


def has_path_separator(value):
    """判断命令名是否含路径分隔符。

    Args:
        value (str): 命令名或路径。

    Returns:
        bool: 含平台路径分隔符时返回 True；空值返回 False。
    """
    if not value:
        return False
    if os.sep in value:
        return True
    return os.altsep is not None and os.altsep in value


def _executable_suffix_candidate(path):
    """返回"补可执行文件后缀"后的候选路径。

    gtest/qtest 的 ``executables`` 写基名时 Windows 会自动补 ``.exe``；自定义
    argv 指向构建产物时也应如此，否则同一份配置在 POSIX 与 Windows 上必须
    写成两个名字。

    Args:
        path (str): 已解析的路径（不含平台可执行文件后缀）。

    Returns:
        str | None: 需要补后缀时返回新路径；已带后缀或平台无后缀时返回 None。
    """
    suffix = host.exe_suffix()
    if not suffix or path.lower().endswith(suffix.lower()):
        return None
    return path + suffix


def _resolve_relative(command, cwd):
    """把含路径分隔符的相对命令按命令自己的 cwd 解析成绝对路径。

    Windows 的 ``CreateProcess`` 解析相对可执行路径以**调用方进程** cwd 为
    基准，子进程 cwd（``Step.cwd``/``[project].root``）对它无效：从项目根之
    外启动 cxx-ci 时会出现 ``--check-config`` 通过、执行 ``[WinError 2]``
    （CI2-2）。POSIX 是 fork 后先 chdir 再 exec，同一写法本来就能工作；统一
    解析成绝对路径让预检、POSIX、Windows 三个基准一致。

    目标路径还不存在时先按原样返回解析结果；Windows 上若补 ``.exe`` 后存在
    则使用补全路径——测试命令指向构建产物时，build 阶段才会产出文件（CI2-6）。

    Args:
        command (tuple): 非 shell 字符串的 argv。
        cwd (str | None): 该命令执行时的工作目录。

    Returns:
        tuple | None: 解析后的命令；无需解析（绝对路径/裸命令名/未知 cwd）
            时返回 None。
    """
    if not command or isinstance(command, str):
        return None
    name = command[0]
    if not cwd or not has_path_separator(name) or is_absolute_path(name):
        return None
    path = os.path.normpath(os.path.join(cwd, name))
    if host.is_windows() and not os.path.isfile(path):
        suffixed = _executable_suffix_candidate(path)
        if suffixed is not None and os.path.isfile(suffixed):
            path = suffixed
    return tuple([path] + list(command[1:]))


def resolve_command(command, cwd, env):
    """返回实际交给子进程执行的命令。

    三类命令按不同规则解析，保证 ``--check-config`` 与真实执行是同一个基准：

    - shell 字符串原样返回（由 shell 解释，路径语义由 shell 决定）；
    - 含路径分隔符的相对路径按命令的 cwd 解析成绝对路径（CI2-2），Windows
      上构建产物写基名时补 ``.exe``（CI2-1/CI2-6）；
    - 裸命令名在 Windows 上按合并后的 PATH 解析（CI-1），POSIX 交给 ``execvp``。

    Args:
        command (str | tuple): 单个命令；字符串表示 shell 命令。
        cwd (str | None): 命令执行时的工作目录。
        env (dict | None): 即将传给子进程的环境变量。

    Returns:
        str | tuple: 解析后的命令；shell 字符串与无法解析的命令原样返回。
    """
    relative = _resolve_relative(command, cwd)
    if relative is not None:
        return relative
    return _resolved_command(command, env)


def run_script_command(command, cwd, timeout_sec, env, *,
                       log_dir, log_name, label, root=None):
    """执行一条项目脚本，统一处理输出、失败信息与日志。

    Args:
        command (list[str]): 脚本 argv；不经过 shell。
        cwd (str): 工作目录。
        timeout_sec (int): 超时秒数。
        env (dict): 完整环境变量。
        log_dir (str): 日志目录。
        log_name (str): 日志文件名，不含扩展名。
        label (str): 输出前缀，例如 ``[gate] 1/2``。
        root (str | None): 项目根，用于日志路径的边界校验（CI3-7）。

    Returns:
        int: 脚本退出码；无法启动或超时按 127/124 返回。
    """
    print("{0}: {1}".format(label, display_command(command)))
    returncode, stdout, stderr = run_script(
        resolve_command(command, cwd, env), cwd, timeout_sec, env=env)
    if stdout:
        print(stdout.rstrip("\n"))
    if stderr:
        sys.stderr.write(stderr.rstrip("\n") + "\n")
    log_path = write_command_log(
        log_dir, log_name, display_command(command), cwd,
        stdout, returncode, stderr, root=root)
    if returncode != 0:
        print("{0} failed with exit code {1}".format(label, returncode))
    if log_path:
        print("{0} log: {1}".format(label, log_path))
    return returncode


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
        returncode, output = run_capture(
            resolve_command(command, cwd, env), cwd=cwd, env=env)
    except OSError as exc:
        output = "cannot execute: %s\n" % exc
        returncode = EXIT_COMMAND_MISSING

    log_path = write_command_log(
        log_dir, log_name, display_command(command), cwd, output, returncode,
        root=root)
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
        if no_tests:
            # 零用例时 ctest 的退出码仍是 0：这里说明"零测试按失败处理"，
            # 不能再打 "command failed with exit code 0" 让读者以为退出码解析错了。
            print('[{0}] command reported no tests (exit code {1})'.format(
                stage, returncode))
        else:
            print('[{0}] command failed with exit code {1}'.format(
                stage, returncode))
        if log_path:
            print('[{0}] log: {1}'.format(stage, log_path))
    return not failed
