# -*- coding: utf-8 -*-
"""外部工具探测：存在性、可执行性与 Windows 候选提示。

四个工具都要回答"这个命令在不在"，差别只在错误类型和报错文案。探测原语
与 Windows 上 make/qmake 的候选名提示集中在这里；需要什么工具、缺了算不算
致命，仍由各工具自己的预检决定——pkg 因格式/链接方式相关的专用文案保留
自己的判断。
"""

import os
from shutil import which

from . import host
from .errors import ConfigError
from .paths import is_absolute_path


def tool_base_name(name):
    """返回工具名去掉目录和平台可执行后缀后的基名。

    Args:
        name (str): 工具名或路径。

    Returns:
        str: 小写基名。
    """
    base = name or ""
    if host.is_windows():
        # 模拟/跨平台场景下传入的 Windows 路径在 POSIX 上不是分隔符，
        # 先统一成正斜杠再取基名；真实 Windows 上两种写法都正确。
        base = base.replace("\\", "/")
    base = os.path.basename(base).lower()
    suffix = host.exe_suffix()
    if suffix and base.endswith(suffix):
        base = base[:-len(suffix)]
    return base


def missing_tool_message(name, label):
    """构造"工具缺失"的错误文案（含 Windows 候选提示）。

    Windows 上没有统一的 make/qmake，MinGW/Qt/MSVC 环境的工具名各不相同；
    缺的是 make 或 qmake 时补一句"试过哪些候选、怎么显式指定"，避免用户只
    看到 not found 却不知道该装什么或配什么。

    Args:
        name (str): 工具名或绝对路径。
        label (str): 错误信息里的用途说明。

    Returns:
        str: 错误文案。
    """
    message = "{0} not found: {1}".format(label, name)
    base = tool_base_name(name)
    if host.is_windows() and base in host.WINDOWS_MAKE_CANDIDATES:
        message += (
            "; checked {0} in PATH; set make to an explicit path in the "
            "tool configuration".format(", ".join(host.WINDOWS_MAKE_CANDIDATES)))
    if host.is_windows() and base in host.WINDOWS_QMAKE_CANDIDATES:
        message += (
            "; checked {0} in PATH; set qmake to an explicit path in the "
            "tool configuration".format(", ".join(host.WINDOWS_QMAKE_CANDIDATES)))
    return message


#: Windows 可执行文件后缀的兜底列表：``PATHEXT`` 未设置/为空时用它判定
#: 绝对路径能否直接作为可执行文件（``shutil.which`` 的裸命令名分支同样按
#: ``PATHEXT`` 补后缀，两条分支必须同一口径）。
_WINDOWS_EXECUTABLE_SUFFIXES = (".exe", ".bat", ".cmd", ".com")


def _windows_executable_suffixes():
    """返回 Windows 可执行后缀（小写、带点，``PATHEXT`` 优先）。

    顺序沿用 ``PATHEXT``（``shutil.which`` 也按该顺序补后缀），再补齐内置
    兜底后缀；``PATHEXT`` 里的项可能没有前导点（少数环境），统一补上。
    ``shutil.which`` 自身会读 ``PATHEXT``，这里保持同一来源，避免预检与执行
    对同一个路径给出不同结论。

    Returns:
        tuple[str, ...]: 小写后缀元组，至少包含 :data:`_WINDOWS_EXECUTABLE_SUFFIXES`。
    """
    suffixes = []
    for item in os.environ.get("PATHEXT", "").split(";"):
        suffix = item.strip().lower()
        if not suffix:
            continue
        if not suffix.startswith("."):
            suffix = "." + suffix
        if suffix not in suffixes:
            suffixes.append(suffix)
    for suffix in _WINDOWS_EXECUTABLE_SUFFIXES:
        if suffix not in suffixes:
            suffixes.append(suffix)
    return tuple(suffixes)


def _windows_absolute_tool_exists(path):
    """按 Windows 可执行后缀判定绝对路径能否被启动。

    Windows 没有 POSIX 可执行位，``os.access(path, os.X_OK)`` 实际只等价于
    "存在"：``notes.txt`` 也会被 ``require_tool(..., "clang-format")`` 接受，
    直到真正执行才报错。这里按扩展名判定：带扩展名的路径必须是可执行后缀
    （``.exe``/``.bat``/``.cmd``/``.com``，``PATHEXT`` 优先）；不带扩展名的
    路径按 ``CreateProcess`` 语义补可执行后缀后再判存在性。

    Args:
        path (str): 绝对路径。

    Returns:
        bool: 平台能直接作为可执行文件启动时返回 True。
    """
    suffixes = _windows_executable_suffixes()
    extension = os.path.splitext(path)[1].lower()
    if extension:
        return extension in suffixes and os.path.isfile(path)
    # 无扩展名：CreateProcess 对显式完整路径（lpApplicationName）不要求扩展名，
    # 扩展名补全只发生在按裸命令名查找时；这里同时接受"无扩展名可执行文件
    # 本身存在"与"同名 .exe/.cmd 等存在"两种布局。
    if os.path.isfile(path):
        return True
    for suffix in suffixes:
        candidate = path + suffix
        if os.path.isfile(candidate):
            return True
    return False


def _absolute_tool_exists(path) -> bool:
    """判断绝对路径对应的工具在本平台能否被启动。

    裸命令名走 ``shutil.which``（Windows 上按 ``PATHEXT`` 补后缀），绝对路径
    分支必须保持同一口径：Windows 的 ``CreateProcess`` 在文件名没有扩展名时
    自动补 ``.exe``，配置里写 ``C:/Qt/6.12/mingw_64/bin/qmake`` 与实际文件
    ``qmake.exe`` 等价；带其它扩展名的普通文件（``.txt``/``.md``）不能因为
    Windows 上 ``X_OK`` 近似"存在性"就被当成可执行工具。POSIX 上仍按
    ``os.access(X_OK)`` 判定。

    Args:
        path (str): 绝对路径。

    Returns:
        bool: 平台能直接作为可执行文件启动时返回 True。
    """
    if host.is_windows():
        return _windows_absolute_tool_exists(path)
    return os.path.isfile(path) and os.access(path, os.X_OK)


def require_tool(name, label, error_cls=None, env=None):
    """要求工具存在且可执行。

    Args:
        name (str): 可执行文件名或绝对路径。
        label (str): 错误信息里的用途说明。
        error_cls (type | None): 失败时抛出的异常类型；None 表示公共
            ``ConfigError``。
        env (dict | None): 用哪组环境变量探测 PATH；None 表示沿用当前进程
            环境。需要"合并后的 PATH"（例如用户在配置里追加工具目录）的
            调用方传入自己的环境字典，探测结果与实际执行时的解析保持一致。

    Returns:
        str: 传入的工具名。

    Raises:
        error_cls: 名称为空，或工具不存在/不可执行。
    """
    error = error_cls or ConfigError
    if not name:
        raise error("{0} is empty".format(label))
    if is_absolute_path(name):
        if not _absolute_tool_exists(name):
            raise error(missing_tool_message(name, label))
        return name
    if env is None:
        # 沿用进程环境：保持原来的调用形状（``which(name)``），不传 path。
        if which(name) is None:
            raise error(missing_tool_message(name, label))
        return name
    search_path = env.get("PATH")
    if search_path is None and host.is_windows():
        # Windows 环境变量名大小写不敏感：合并后的环境字典可能保留的是
        # 系统里的原始键名（例如 "Path"），不能只按 "PATH" 取。
        for key, value in env.items():
            if str(key).upper() == "PATH":
                search_path = value
                break
    if search_path is None:
        # 传入环境没有 PATH 时，执行期的查找口径是平台的默认搜索路径
        # （POSIX execvp 在 PATH 缺失时用 confstr 默认值），不能退回进程
        # 环境：否则预检会放行一条实际子进程找不到的工具。
        search_path = os.defpath
    if which(name, path=search_path) is None:
        raise error(missing_tool_message(name, label))
    return name
