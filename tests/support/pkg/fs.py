# -*- coding: utf-8 -*-
"""文件读写相关的测试辅助。"""

import os


def write_text(path, text):
    """把文本按 UTF-8 写入文件并返回路径。

    Args:
        path (str): 目标文件路径。
        text (str): 文件内容。

    Returns:
        str: 写入的文件路径。
    """
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(text)
    return path


# TOML 基本字符串里必须转义的字符。反斜杠在 Windows 路径里是分隔符，
# 但在 TOML 中是转义前缀（``C:\Users`` 会被当成非法 ``\U`` 转义）。
_TOML_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def dist_entries(root):
    """返回 ``<root>/dist`` 下的条目名（目录不存在时为空列表）。

    Args:
        root (str): 临时根目录。

    Returns:
        list[str]: 排序后的条目名。
    """
    dist = os.path.join(root, "dist")
    return sorted(os.listdir(dist)) if os.path.isdir(dist) else []


def toml_quote(value):
    """把值转成合法的 TOML 基本字符串字面量（含两侧双引号）。

    测试 fixture 经常把 ``os.path`` 生成的真实路径直接拼进 TOML 双引号
    字符串；Windows 路径的 ``\\`` 被 TOML 当作转义前缀，导致整份配置
    解析失败（POSIX 路径碰巧不受影响）。统一用本函数生成值字面量后，同一
    份 fixture 在 POSIX 与 Windows 上都能被解析，且解析回来的字符串与原
    路径逐字符一致。

    Args:
        value: 要写入 TOML 的值；会先转成 ``str``。

    Returns:
        str: 形如 ``"C:\\path"`` 的 TOML 基本字符串字面量。
    """
    quoted = []
    for char in str(value):
        quoted.append(_TOML_ESCAPES.get(char, char))
    return '"%s"' % "".join(quoted)


def ensure_parent(path):
    """创建路径的父目录（不存在时）。

    Args:
        path (str): 文件路径。
    """
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)


def write_bytes(path, payload):
    """把任意字节串写入文件并返回路径（用于构造畸形二进制输入）。

    Args:
        path (str): 目标文件路径。
        payload (bytes): 要写入的内容。

    Returns:
        str: 写入的文件路径。
    """
    ensure_parent(path)
    with open(path, "wb") as stream:
        stream.write(payload)
    return path
