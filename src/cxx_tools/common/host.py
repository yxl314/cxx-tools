# -*- coding: utf-8 -*-
"""宿主平台层：平台判定、环境合并、输出解码、进程组与文件权限。

平台分叉集中在这一个模块：其余模块只通过 ``host.xxx()`` 触达平台差异，
不直接判断 ``os.name``、不直接操作 ``os.chmod``、不自行解码子进程输出。
四个工具包共用这一份实现（合并前每个包各有一份 host 模块）。

本模块只依赖标准库，兼容 Python 3.8+。
"""

from __future__ import annotations

import locale
import os
import shutil
import signal
import subprocess
import sys


# Windows 上没有统一的 make。按这个顺序探测 PATH，都找不到时退回 nmake。
WINDOWS_MAKE_CANDIDATES = ("mingw32-make", "make", "jom", "nmake")

# Windows 上 Qt6 与 Qt5 的 qmake 名字并不统一：Qt6 是 qmake6，Qt5 是
# qmake-qt5（没有 qmake5）。按这个顺序探测 PATH，取第一个存在的名字。
WINDOWS_QMAKE_CANDIDATES = ("qmake6", "qmake", "qmake-qt5", "qmake5")

# 配置里显式写出的 Linux qmake 名字在 Windows 上找不到时，按这张表做确定性
# 映射（不猜 Qt 版本、不改探测顺序）：qmake5 -> qmake-qt5（MSYS2 的 Qt5 包），
# qmake6 -> qmake（MSYS2 的 qmake.exe 就是 Qt6 的）。
WINDOWS_QMAKE_ALIASES = {
    "qmake5": ("qmake-qt5",),
    "qmake6": ("qmake",),
}

# Windows 常量只在 Windows 解释器上存在。测试会在 POSIX 上 monkeypatch
# is_windows() 覆盖 Windows 分支；用 getattr 取值（POSIX 上为 0），避免
# 导入本模块时 AttributeError。私有常量：只应经由 new_process_group_kwargs()
# 使用。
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

def path_sep():
    """返回本平台的主路径分隔符。

    与 :data:`os.sep` 取值一致；单独暴露是为了让"按分隔符拆分/替换"这类
    代码显式依赖平台层，测试可以替换它来覆盖两条分支。

    Returns:
        str: Windows 返回 ``\\``，POSIX 返回 ``/``。
    """
    return "\\" if is_windows() else "/"

def default_jobs():
    """返回默认并行度：本机逻辑核数。

    代替 POSIX 命令 ``nproc`` 的跨平台写法。``os.cpu_count()`` 拿不到核数
    （返回 None）时退回 4；单核机器如实返回 1。

    Returns:
        int: 并行度。
    """
    return os.cpu_count() or 4

def default_qmake():
    """返回本平台默认的 qmake 命令名。

    POSIX 上保持 ``qmake``（由发行版/包装脚本决定 Qt 版本）；Windows 上按
    :data:`WINDOWS_QMAKE_CANDIDATES` 的顺序探测 PATH，取第一个存在的名字。
    都不存在时返回第一个候选，交给预检给出可操作错误。

    Returns:
        str: qmake 命令名。
    """
    if not is_windows():
        return "qmake"
    for name in WINDOWS_QMAKE_CANDIDATES:
        if shutil.which(name) is not None:
            return name
    return WINDOWS_QMAKE_CANDIDATES[0]

def is_executable(path):
    """判断文件是否可作为可执行文件。

    Windows 没有可执行位（文件能否执行由扩展名/PATHEXT 决定），这里不做
    假判断，一律返回 True——脚本或测试程序真的跑不起来时由执行阶段报告，
    而不是在加载/计划阶段报一个本平台不存在的"没有执行权限"。

    Args:
        path (str): 文件路径。

    Returns:
        bool: POSIX 上返回 ``os.access(path, os.X_OK)``，Windows 上恒为 True。
    """
    if is_windows():
        return True
    return os.access(path, os.X_OK)

def configure_stdio():
    """在 Windows 上把 stdout/stderr 切到 UTF-8。

    Windows 控制台交互式输出走 UTF-8，但重定向到文件/管道时 Python 用本机
    locale 代码页（如 cp1252）编码；打印中文提示会 ``UnicodeEncodeError``
    让门禁以 traceback 失败。这里只在 Windows 上 reconfigure，POSIX 保持
    原样（通常已是 UTF-8）；``errors="replace"`` 保证不可编码字符不会阻断
    日志输出。

    Returns:
        None
    """
    if not is_windows():
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue

def preferred_encoding():
    """返回本机 locale 偏好的文本编码名。

    单独抽成函数是为了让 :func:`decode_output` 可以在测试里替换它，模拟
    Windows 中文系统的 GBK（CP936）。

    Returns:
        str: 编码名，例如 ``UTF-8``、``cp936``。
    """
    return locale.getpreferredencoding(False) or "utf-8"

def _decode_line(line, encodings):
    """按候选编码解码一行字节。

    Args:
        line (bytes): 一行字节（不含行分隔符，可能带行尾的 ``\\r``）。
        encodings (list[str]): 候选编码，按优先级排列。

    Returns:
        str: 解码后的文本；所有候选都失败时才宽松替换。
    """
    for encoding in encodings:
        try:
            return line.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return line.decode("utf-8", "replace")

def decode_output(data):
    """把子进程的原始字节解码为文本。

    逐行解码：同一份输出里可能同时有 UTF-8（MSYS2 工具）和本地代码页
    （cmd.exe、原生工具）两种编码。整段解码时只要有一行解不开，整段就会
    回退，把本来能解对的行也解错——Windows 上表现为 GBK 中文继续乱码，
    或本来正确的 UTF-8 中文被当成 GBK 解成乱码。这里逐行先试 UTF-8 严格
    解码，Windows 上再试本机 locale 编码（中文系统的 GBK/CP936），都不行
    才宽松替换；行尾保持原样。同一行内混有两种编码时无法可靠区分，按候选
    顺序取第一个能严格解码的编码——这是逐行解码剩下的已知限制。

    只按 ``b"\\n"`` 切分，不用 :meth:`bytes.splitlines`：后者把 ``0x85``
    等也当行边界，而 ``0x85`` 是 GBK 的合法尾字节，会把一个汉字劈成两半。
    UTF-8 续字节和 GBK 尾字节都不会是 ``0x0A``，按 ``\\n`` 切分是安全的。

    POSIX 上候选编码只有 UTF-8，逐行替换与整段替换结果一致，和改动前逐字节
    相同。

    Args:
        data (bytes | None): 子进程输出。

    Returns:
        str: 解码后的文本；非法字节替换为 U+FFFD。
    """
    data = data or b""
    if not data:
        return ""
    encodings = ["utf-8"]
    if is_windows():
        encodings.append(preferred_encoding())
    return "\n".join(
        _decode_line(line, encodings) for line in data.split(b"\n"))

def set_file_mode(path, mode):
    """设置文件权限位。

    Windows 的 chmod 只对只读位有意义，设置失败也只说明文件属性没改成功，
    不该让已经写入的内容回滚；POSIX 上保持严格语义，失败继续抛出，由调用
    方转成 ``StandardizeError``。

    Args:
        path (str): 文件路径。
        mode (int): 权限位。

    Raises:
        OSError: POSIX 上权限设置失败。
    """
    if not is_windows():
        os.chmod(path, mode)
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass
