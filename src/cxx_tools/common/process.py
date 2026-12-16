# -*- coding: utf-8 -*-
"""外部进程执行层：一次性命令、脚本与超时/中断收尾。

上层只关心 :class:`CommandResult` 与 :func:`run_capture` / :func:`run_script`
的返回值，不必重复处理超时、进程树收尾与输出编码。平台差异（进程树
收尾、环境合并、输出解码）由 :mod:`cxx_tools.common.host` 提供。

四个工具共用这一份实现：audit/standardize 的 ``run_command``、pkg 的
``run``、ci 的 ``run_capture`` 与 hooks/扩展的 ``run_script`` 都落到这里。
``run_command`` 支持用 ``input_text`` 从 stdin 传入文本，供 clang-format
这类从标准输入读取源码的工具使用；``normalize_newlines=False`` 可保留
工具输出的原始行尾，便于把 stdout 原样写回源文件。
"""

import ntpath
import os
import shlex
import signal
import subprocess
import tempfile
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

        stdout 与 stderr 之间只用一个换行分隔：stdout 已经以换行结尾时不再
        额外插入空行（``"a\n" + "b"`` 合并为 ``"a\nb"``，不是 ``"a\n\nb"``）。

        Returns:
            str: stdout 与 stderr 合并后的文本，去除首尾空白。
        """
        separator = ""
        if self.stdout and self.stderr and not self.stdout.endswith("\n"):
            separator = "\n"
        return (self.stdout + separator + self.stderr).strip()

    @property
    def ok(self) -> bool:
        """返回命令是否成功。

        Returns:
            bool: 返回码为 0 时返回 True。
        """
        return self.returncode == 0


def _normalize_newlines(text: str) -> str:
    """统一换行符：``\r\n`` 与孤立的 ``\r`` 都归一为 ``\n``。

    ``run_command`` 自己解码字节、不经过 ``subprocess`` 的文本模式，因此
    这一步必须显式做，否则输出会保留 ``\r``。

    Args:
        text (str): 解码后的文本。

    Returns:
        str: 换行归一化后的文本。
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _identity(text: str) -> str:
    """原样返回文本（用于关闭行尾归一化）。

    Args:
        text (str): 解码后的文本。

    Returns:
        str: 未经修改的文本。
    """
    return text


def _normalize_batch_path(command):
    """Windows 批处理入口改成反斜杠路径。

    配置里为了 TOML 可读性常把路径写成 ``C:/...``；``cmd.exe`` 会把
    正斜杠批处理路径当成驱动器名加参数。这里只改写入口，``.exe`` 等
    不受影响。
    """
    if not command or not host.is_windows():
        return command
    executable = command[0]
    if executable.lower().endswith((".cmd", ".bat")):
        return [ntpath.normpath(executable)] + list(command[1:])
    return command


def _quote_batch_argument(value):
    """为批处理命令行生成一个不会被 cmd 解释的参数。

    批处理入口（``.cmd``/``.bat``）不能直接交给 ``CreateProcess``，必须经
    ``cmd.exe /c`` 拼一条命令行；批处理里的 ``%*`` 还会再经历一次 cmd 解析，
    因此每个参数都必须整体加引号，让 ``|``/``&``/括号/分号在引号内成为字面
    量，并让含空格、含双引号的参数保持完整。

    引号内部的 ``"`` 按 cp 的批处理规则写成 ``""``（成对引号在 cmd 与 CRT
    两层解析后仍然是字面量引号，且不会让引号状态失衡）；参数结尾的连续反
    斜杠加倍，否则反斜杠会把收尾引号转义掉，``cmd`` 不闭合引号后把后续参数
    并进同一个 argv。

    这个组合在 win11 真机矩阵里覆盖了空格、``|``、``&``、括号、``^``、
    ``!``、``%``（单个百分号）、JSON/``-DNAME="..."`` 等形态（见
    ``tests/unit/common/test_process.py`` 的批处理用例）。

    已知限制：``cmd`` 解析批处理命令行时会展开 ``%VAR%``，参数里出现成对的
    ``%...%`` 无法通过引号转义。——这是 ``cmd`` 的语义限制，调用方需要字面
    ``%VAR%`` 时应改用非批处理入口。

    Args:
        value (str): 单个参数。

    Returns:
        str: 已加引号、可直接拼进 ``cmd.exe /c`` 命令行文本的参数。
    """
    body = value.replace('"', '""')
    trailing = len(body) - len(body.rstrip("\\"))
    if trailing:
        # 结尾反斜杠加倍：否则最后一个反斜杠会转义收尾引号。
        body += "\\" * trailing
    return '"' + body + '"'


def _batch_command(command):
    """把批处理入口包装成显式 ``cmd.exe /c`` 字符串调用。

    传 list 给 ``subprocess`` 时它会再次按 CRT 规则拼命令行，正则里的
    ``|`` 会重新暴露给 cmd；这里自己拼一条已引号化的命令行。批处理里的
    ``%*`` 展开后还要经第二次 cmd 解析，所以每个参数都必须带引号。
    """
    normalized = _normalize_batch_path(command)
    line = " ".join(_quote_batch_argument(item) for item in normalized)
    comspec = os.environ.get("COMSPEC") or "cmd.exe"
    return '"{0}" /d /v:off /s /c "{1}"'.format(comspec, line)


def _start_new_process_group(kwargs):
    """让子进程以独立进程组启动，便于按组清理整棵进程树。

    只补充平台相关的启动参数，其余 Popen 参数由调用方提供。

    Args:
        kwargs (dict): 传给 ``subprocess.Popen`` 的关键字参数（原地修改）。
    """
    if host.is_windows():
        # CREATE_NEW_PROCESS_GROUP 配合 taskkill /T 才能收掉子进程树。
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if flags:
            kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True


def _process_group_id(process):
    """返回 POSIX 上子进程的进程组 ID；Windows 或取不到时返回 None。

    进程组 ID 要在子进程还活着时记下来：直接子进程退出后
    ``os.getpgid(pid)`` 会失败，但检查组里的孙进程仍需用它。

    Args:
        process (subprocess.Popen): 刚启动的子进程。

    Returns:
        int | None: 进程组 ID。
    """
    if host.is_windows():
        return None
    try:
        return os.getpgid(process.pid)
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _missing_cwd_result(recorded, cwd, elapsed):
    """构造"工作目录不可用"的结果（退出码 126，不是 127）。

    区分"不存在"与"存在但不是目录"：后者旧实现由 Popen 的 OSError 带出
    errno 文案，预检提前拦截时文案也必须准确，否则用户会对着一个明明存在
    的文件路径排查"目录不存在"。

    Args:
        recorded (list[str]): 记录用的命令。
        cwd: 工作目录。
        elapsed (float): 已耗时秒数。

    Returns:
        CommandResult: 返回码为 ``EXIT_CANNOT_EXECUTE`` 的结果。
    """
    path = str(cwd)
    if os.path.lexists(path) and not os.path.isdir(path):
        if os.path.islink(path) and not os.path.exists(path):
            detail = "working directory does not exist: {0}"
        else:
            detail = "working directory is not a directory: {0}"
    else:
        detail = "working directory does not exist: {0}"
    return CommandResult(
        recorded, EXIT_CANNOT_EXECUTE, "",
        "[cannot execute] " + detail.format(cwd), elapsed)


def run_command(
    command: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
    input_text: str | None = None,
    normalize_newlines: bool = True,
) -> CommandResult:
    """执行子进程并收集 stdout/stderr。

    子进程以独立进程组启动：超时或被打断时按组收掉整棵进程树，脚本拉起的
    后台进程不会残留。工作目录不存在属于"命令跑不起来"（126），与可执行
    文件不存在（127）区分开。

    Args:
        command (list[str]): 命令及参数。
        cwd (Path | None): 工作目录。
        env (dict[str, str] | None): 额外环境变量。
        timeout (int | None): 超时秒数。
        input_text (str | None): 需要从 stdin 传入的文本；None 表示继承
            当前进程的 stdin。文本统一按 UTF-8 编码，解码仍走
            :func:`host.decode_output`。
        normalize_newlines (bool): 是否把输出行尾归一化为 LF。抓取日志时
            保持 True；需要把 stdout 原样写回、保留源文件行尾的文本处理
            工具（如 clang-format）传 False。

    Returns:
        CommandResult: 执行结果；超时返回码为 124，可执行文件不存在为
        127，其它无法执行的情况（权限不足、工作目录不存在等）为 126。
    """
    command = list(command)
    display = " ".join(command)
    recorded = list(command)
    executable = command
    if host.is_windows() and command and command[0].lower().endswith(
            (".cmd", ".bat")):
        executable = _batch_command(command)
    merged_env = host.merge_env(os.environ, env or {})
    payload = None if input_text is None else input_text.encode("utf-8")
    normalize = _normalize_newlines if normalize_newlines else _identity
    started = datetime.now()

    def elapsed():
        """返回自开始执行以来的秒数。

        Returns:
            float: 秒数。
        """
        return (datetime.now() - started).total_seconds()

    if cwd and not os.path.isdir(str(cwd)):
        return _missing_cwd_result(recorded, cwd, elapsed())

    kwargs = {
        "cwd": str(cwd) if cwd else None,
        "env": merged_env,
        "stdin": subprocess.PIPE if payload is not None else None,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    _start_new_process_group(kwargs)
    try:
        proc = subprocess.Popen(executable, **kwargs)
    except FileNotFoundError as exc:
        # cwd 在检查之后才被删掉的竞态：subprocess 报的 filename 是工作
        # 目录而不是可执行文件时，仍按"无法执行"收敛为 126。
        if (cwd and exc.filename
                and os.path.abspath(str(exc.filename))
                == os.path.abspath(str(cwd))):
            return _missing_cwd_result(recorded, cwd, elapsed())
        return CommandResult(
            recorded, EXIT_COMMAND_MISSING, "",
            "[command not found] {0}".format(exc.filename or display),
            elapsed())
    except ValueError as exc:
        # argv/cwd/env 里含 NUL 等"参数本身非法"的情况：subprocess 抛的是
        # ValueError 而不是 OSError。它同样意味着"这条命令跑不起来"，
        # 不能穿透成本工具的 traceback。
        return CommandResult(
            recorded, EXIT_CANNOT_EXECUTE, "",
            "[cannot execute] {0}".format(exc), elapsed())
    except OSError as exc:
        # 权限不足（EACCES）、路径里有 NUL（ValueError 之外的 ENOTDIR）等
        # 同样属于"这条命令跑不起来"，不是"检查发现代码有问题"。
        return CommandResult(
            recorded, EXIT_CANNOT_EXECUTE, "",
            "[cannot execute] {0}".format(exc), elapsed())

    process_group = _process_group_id(proc)
    try:
        raw_stdout, raw_stderr = proc.communicate(
            input=payload, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        err = exc.stderr or b""
        if isinstance(out, bytes):
            out = host.decode_output(out)
        if isinstance(err, bytes):
            err = host.decode_output(err)
        # 超时只杀直接子进程会留下脚本拉起的孙进程；按进程组清理后再
        # 收一次输出（重试 communicate 不会丢已经读到的数据；此时不能再传
        # input，第一次 communicate 已经开始通信）。
        _terminate(proc, process_group)
        try:
            out, err = proc.communicate(timeout=5)
            out = host.decode_output(out or b"")
            err = host.decode_output(err or b"")
        except subprocess.TimeoutExpired:
            pass
        return CommandResult(
            recorded, EXIT_TIMEOUT,
            normalize(out),
            normalize(err + "\n[timeout]").strip(),
            elapsed())
    except BaseException:
        # Ctrl-C 等异常也必须收掉整棵进程树：否则构建进程继续往即将删除
        # 的工作目录写文件，或者在收尾阶段挂住调用方。
        _terminate(proc, process_group)
        try:
            proc.communicate(timeout=5)
        except BaseException:
            pass
        raise
    return CommandResult(
        recorded, proc.returncode,
        normalize(host.decode_output(raw_stdout or b"")),
        normalize(host.decode_output(raw_stderr or b"")),
        elapsed())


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

def _terminate(process, group_id=None):
    """终止进程；POSIX 清理整个进程组，Windows 清理进程树。

    Args:
        process (subprocess.Popen): 正在运行的进程。
        group_id (int | None): POSIX 进程组 ID；子进程已经退出时
            ``os.getpgid(process.pid)`` 会失败，但孙进程可能还活着，启动时
            记下的组 ID 仍能清掉它们。None 表示按 PID 现取。
    """
    if host.is_windows():
        try:
            if _kill_tree_windows(process.pid):
                return
            process.kill()
        except AttributeError:
            process.kill()
        except OSError:
            pass
        return
    group = group_id
    if group is None:
        try:
            group = os.getpgid(process.pid)
        except (AttributeError, OSError, TypeError, ValueError):
            group = None
    try:
        if group is None:
            # 取不到进程组（例如最小进程替身）：退化为只结束直接子进程。
            process.kill()
        else:
            os.killpg(group, signal.SIGKILL)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass

def run_script(command, cwd, timeout_sec, env=None):
    """执行项目提供的脚本 argv。

    默认不经过 shell，因此命令和参数不会被二次解释；Windows 的
    ``.cmd``/``.bat`` 入口例外，必须经 ``cmd.exe /c`` 并按 cmd 规则引号化
    （见 :func:`_batch_command`）。脚本自己负责平台差异。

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
    # 独立进程组让超时/中断能终止脚本拉起的子进程树。
    _start_new_process_group(kwargs)
    executable = list(command)
    if (host.is_windows() and executable
            and str(executable[0]).lower().endswith((".cmd", ".bat"))):
        # 批处理在 Windows 上由 cmd.exe 执行：shell=False 也逃不掉 cmd 的
        # 二次解析，参数里的 | & ( ) 会直接破坏命令行。复用 run_command 的
        # 显式 ``cmd /d /s /c`` 引号化命令行（CI2-3）。
        executable = _batch_command(executable)

    try:
        process = subprocess.Popen(executable, **kwargs)
    except OSError as exc:
        return (EXIT_COMMAND_MISSING, "",
                "cannot execute {0}: {1}".format(command[0], exc))
    except ValueError as exc:
        # argv/cwd/env 含 NUL 等非法参数：同属"无法启动"，返回 127 而不是
        # 把 ValueError 穿透给调用方。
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
    except BaseException:
        # Ctrl-C 等异常也必须收掉脚本进程树：脚本以独立进程组启动，不会
        # 自动收到终端的 SIGINT，否则 CI 退出后它仍可能修改项目。
        _terminate(process)
        try:
            process.communicate(timeout=5)
        except BaseException:
            pass
        raise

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
    （UTF-8 优先，Windows 回退本机编码）；被打断时按进程组收掉整棵进程树
    再抛，避免构建进程继续往即将删除的工作目录写文件。

    输出先落到临时文件而不是管道：命令留下的后台进程会继承 stdout，管道要
    等所有写端关闭才能读到 EOF（``sh -c 'sleep 3 & exit 0'`` 正常结束也会白
    等 3 秒，常驻 daemon 则永久挂起）。临时文件没有这个问题，``communicate``
    只等直接子进程退出；这些后台进程按 shell 语义继续运行，不主动杀掉。

    Args:
        command (list[str] | str): argv 列表，或交给 shell 的命令字符串。
        cwd (str | None): 工作目录。
        env (dict | None): 完整环境变量；None 表示继承当前进程。

    Returns:
        tuple[int, str]: 返回码与合并输出文本。

    Raises:
        OSError: 可执行文件不存在或无法启动（由调用方转成各自的错误类型）；
            argv/cwd/env 里含 NUL 等非法参数（subprocess 抛 ValueError）也
            收敛为 OSError，调用方只需处理一种"跑不起来"的异常。
    """
    is_shell = isinstance(command, str)
    if (not is_shell and command and host.is_windows()
            and str(command[0]).lower().endswith((".cmd", ".bat"))):
        # 批处理参数同样要按 cmd 规则引号化，见 run_script 的说明（CI2-3）。
        command = _batch_command(list(command))
    kwargs = {
        "cwd": cwd,
        "env": env,
        "shell": is_shell,
    }
    _start_new_process_group(kwargs)
    with tempfile.TemporaryFile() as output:
        kwargs["stdout"] = output
        kwargs["stderr"] = subprocess.STDOUT
        try:
            process = subprocess.Popen(command, **kwargs)
        except ValueError as exc:
            # 参数本身非法（例如含 NUL）时 subprocess 抛 ValueError；这里统一成
            # OSError，保持"无法启动"的单一异常契约。
            raise OSError("cannot start command: {0}".format(exc)) from exc
        process_group = _process_group_id(process)
        try:
            # stdout/stderr 已重定向到临时文件，communicate 不再等管道 EOF，
            # 只等直接子进程退出；命令留下的后台进程不会拖住调用方。
            process.communicate()
        except BaseException:
            # Ctrl-C 等异常：直接子进程还在跑就按进程组收掉整棵树再抛；
            # 已经结束（可能只剩孙进程）时沿用原语义不再重复终止。
            if process.poll() is None:
                _terminate(process, process_group)
                process.communicate()
            raise
        output.seek(0)
        raw_output = output.read()
    return process.returncode, host.decode_output(raw_output or b"")
