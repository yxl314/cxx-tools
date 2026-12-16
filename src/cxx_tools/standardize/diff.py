# -*- coding: utf-8 -*-
"""unified diff 生成和写盘。"""

import difflib
import os

from ..common.errors import ConfigError


#: 本工具写出的 unified diff 首行前缀：``make_diff`` 的 ``--- a/<路径>``，
#: 或 git 风格的 ``diff --git``。写盘前的覆盖保护据此识别"这是上一次的
#: diff"，与 audit 报告护栏的"内容识别"同一口径（只按后缀会被 ``.txt`` 骗
#: 过：``CMakeLists.txt`` 的后缀也是 ``.txt``）。
PRIOR_DIFF_HEADERS = ("--- a/", "diff --git ")

#: 识别首行时最多读取的字节数；大 diff 不需要整个读进内存。
_HEAD_LIMIT = 8192


def make_diff(relative_path, original, result):
    """生成单个文件的 unified diff。

    diff 的 ``a/``、``b/`` 前缀固定使用 ``/`` 分隔并统一为相对路径，与 git
    的约定一致：Windows 上 ``os.sep`` 是反斜杠，原样写入会让生成出来的 diff
    既不符合 patch 格式，也不能在另一平台上应用。

    Args:
        relative_path (str): 相对项目根目录的路径（可以是平台分隔符）。
        original (str): 原始文本。
        result (str): 处理后的文本。

    Returns:
        str: unified diff；内容无变化时返回空字符串。
    """
    name = relative_path.replace(os.sep, "/")
    old_lines = original.splitlines(True)
    new_lines = result.splitlines(True)
    lines = list(difflib.unified_diff(
        old_lines, new_lines,
        fromfile="a/" + name,
        tofile="b/" + name,
        lineterm="\n"))
    if not lines:
        return ""
    # unified diff 是文本 patch 格式，行尾必须是 LF：源文件是 CRLF 时
    # splitlines(True) 会把 \r 带进内容行，写出的 diff 会一半 LF 一半
    # CRLF，跨平台 patch 工具会按内容里的 \r 匹配而失败。没有行尾换行的
    # 内容行必须补 "\ No newline at end of file"，否则 patch 会凭空补一个
    # 换行，与暂存结果不一致。
    rendered = []
    for line in lines:
        if line.endswith(("\n", "\r")):
            rendered.append(line.rstrip("\r\n") + "\n")
        else:
            rendered.append(line + "\n")
            rendered.append("\\ No newline at end of file\n")
    return "".join(rendered)


def _read_head(path):
    """读取文件开头（识别首行用）；读不出来时返回 None。

    Args:
        path (str): 文件路径。

    Returns:
        str | None: 开头文本；无法读取时为 None。
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            return stream.read(_HEAD_LIMIT)
    except OSError:
        return None


def is_safe_diff_target(path):
    """判断 diff 写盘目标是否可安全覆盖。

    覆盖保护不能只看后缀：``CMakeLists.txt`` 的后缀是 ``.txt``，落在旧实现
    的黑名单之外，配置笔误就会把它截断成 0 字节。与 audit 的报告护栏对齐，
    只有下面三种目标允许写盘：

    - 目标不存在（含悬空符号链接指向的不存在位置）；
    - 目标为空文件（上一次没有改动、或上次写到一半）；
    - 目标首行可识别为本工具写出的 diff（:data:`PRIOR_DIFF_HEADERS`）。

    ``realpath`` 由调用方负责（配置加载阶段还要求目标落在项目根内）：这里
    只按解析后的真实目标判断内容，符号链接不会绕过内容识别。

    Args:
        path (str): 写盘目标路径（可以尚不存在）。

    Returns:
        bool: 可安全覆盖时返回 True；已有非 diff 文件时返回 False。
    """
    real = os.path.realpath(os.path.abspath(path))
    if not os.path.exists(real):
        return True
    if not os.path.isfile(real):
        return False
    try:
        if os.stat(real).st_size == 0:
            return True
    except OSError:
        return False
    head = _read_head(real)
    if head is None:
        return False
    first_line = next(
        (line.strip() for line in head.splitlines() if line.strip()), "")
    return any(first_line.startswith(header) for header in PRIOR_DIFF_HEADERS)


def check_diff_target(path):
    """写 diff 前确认目标可覆盖；否则抛 :class:`ConfigError`。

    配置加载阶段已经校验过一次，这里在真正打开文件前再检查一次：配置加载
    与写盘之间目标可能被替换成用户文件（TOCTOU），不能拿旧结论直接截断。

    Args:
        path (str): diff 输出文件路径。

    Raises:
        ConfigError: 目标已是项目文件/用户文件，且不是上一次的 diff。
    """
    if is_safe_diff_target(path):
        return
    raise ConfigError(
        "standardize.diff must not overwrite an existing file: {0} (it is "
        "not a previous cxx-standardize diff); choose a dedicated diff output "
        "path or remove the stale file".format(path))


def write_diff(path, entries):
    """按文件路径排序后写入合并 diff。

    Args:
        path (str): diff 输出文件路径。
        entries (list[dict]): 每项包含 ``path``、``original``、``result``。

    Returns:
        str: 实际写入路径。

    Raises:
        ConfigError: 目标不是上一次的 diff，覆盖会破坏项目文件。
    """
    check_diff_target(path)
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(path, "w", encoding="utf-8", newline="") as stream:
        for entry in sorted(entries, key=lambda item: item["path"]):
            text = make_diff(
                entry["path"], entry["original"], entry["result"])
            if text:
                stream.write(text)
    return path
