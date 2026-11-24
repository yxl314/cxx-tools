# -*- coding: utf-8 -*-
"""unified diff 生成和写盘。"""

import difflib
import os

from ..common import host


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
    name = relative_path.replace(host.path_sep(), "/")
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


def write_diff(path, entries):
    """按文件路径排序后写入合并 diff。

    Args:
        path (str): diff 输出文件路径。
        entries (list[dict]): 每项包含 ``path``、``original``、``result``。

    Returns:
        str: 实际写入路径。
    """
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
