# -*- coding: utf-8 -*-
"""宿主平台判定与平台相关的基础操作。

平台分叉集中在这一个模块：其余模块不再直接判断 ``os.name``、``chmod``
或子进程输出的编码。两个工具包各有一份同名模块（``ci_tool.host`` /
``standardize_tool.host``），不互相 import，保持"包可以单独拷走"的部署
模型。

本模块只依赖标准库，兼容 Python 3.8+。
"""

import locale
import os
import shutil
import sys


# Windows 上没有统一的 make。按这个顺序探测 PATH，都找不到时退回 nmake。
WINDOWS_MAKE_CANDIDATES = ("mingw32-make", "make", "jom", "nmake")

# Windows 上 Qt6 与 Qt5 的 qmake 名字并不统一：Qt6 是 qmake6，Qt5 是
# qmake-qt5（没有 qmake5）。按这个顺序探测 PATH，取第一个存在的名字。
WINDOWS_QMAKE_CANDIDATES = ("qmake6", "qmake", "qmake-qt5", "qmake5")

# Windows 上 Qt5/Qt6 的 qmake 命名与 Linux 不同。配置里显式写出的 Linux 名字
# 在 Windows 上找不到时，按这张表做确定性映射（不猜 Qt 版本、不改探测顺序）：
# qmake5 → qmake-qt5（MSYS2 的 Qt5 包），qmake6 → qmake（MSYS2 的 qmake.exe
# 就是 Qt6 的）。解析逻辑在各包的配置读取处，host 只提供数据和平台判定。
WINDOWS_QMAKE_ALIASES = {
    "qmake5": ("qmake-qt5",),
    "qmake6": ("qmake",),
}


def is_windows():
    """判断当前解释器是否运行在 Windows 上。

    Returns:
        bool: Windows 返回 True，POSIX 返回 False。
    """
    return os.name == "nt"


def path_sep():
    """返回本平台的主路径分隔符。

    与 :data:`os.sep` 取值一致；单独暴露是为了让"按分隔符拆分/替换"这类
    代码显式依赖平台层，测试可以替换它来覆盖两条分支。

    Returns:
        str: Windows 返回 ``\\``，POSIX 返回 ``/``。
    """
    return "\\" if is_windows() else "/"


def default_qmake():
    """返回本平台默认的 qmake 命令名。

    POSIX 上保持 ``qmake``（由发行版/包装脚本决定 Qt 版本）；Windows 上按
    :data:`WINDOWS_QMAKE_CANDIDATES` 的顺序探测 PATH，取第一个存在的名字；
    都不存在时返回第一个候选，由调用方给出可操作错误。

    Returns:
        str: qmake 命令名。
    """
    if not is_windows():
        return "qmake"
    for name in WINDOWS_QMAKE_CANDIDATES:
        if shutil.which(name) is not None:
            return name
    return WINDOWS_QMAKE_CANDIDATES[0]


def default_make():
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

    逐行解码：clang-format/clang-tidy 的输出里可能同时出现 UTF-8 和本地
    代码页两种编码。整段解码时只要有一行解不开，整段就会回退，把本来能解
    对的行也解错。这里逐行先试 UTF-8 严格解码，Windows 上再试本机 locale
    编码（中文系统的 GBK/CP936），都不行才宽松替换；行尾保持原样。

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
