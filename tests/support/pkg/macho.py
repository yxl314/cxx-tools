# -*- coding: utf-8 -*-
"""测试用的合成 Mach-O 文件生成器。

不依赖 macOS 工具链；生成的头部/load command 足够让纯 Python 解析器识别
依赖和 rpath，用于跨平台测试 macOS 分支。
"""

import struct


LC_LOAD_DYLIB = 0x0C
LC_RPATH = 0x1C
MH_EXECUTE = 2
MH_DYLIB = 6


def _command(payload, command):
    size = 8 + len(payload)
    padded = (size + 7) // 8 * 8
    return struct.pack("<II", command, padded) + payload + b"\0" * (
        padded - size)


def _dylib(name, command=LC_LOAD_DYLIB):
    return _command(struct.pack("<I", 24) + struct.pack("<III", 2, 0, 0) +
                    name.encode("utf-8") + b"\0", command)


def _rpath(value):
    return _command(struct.pack("<I", 12) + value.encode("utf-8") + b"\0",
                    LC_RPATH)


def write_macho(path, dependencies=(), rpaths=(), filetype=MH_EXECUTE,
                arch=0x01000007, executable=True):
    """写一个 thin Mach-O 文件。

    Args:
        path (str): 目标路径。
        dependencies (iterable[str]): 依赖 install name 列表。
        rpaths (iterable[str]): LC_RPATH 列表。
        filetype (int): MH_EXECUTE 或 MH_DYLIB。
        arch (int): Mach-O CPU type；默认 x86_64。
        executable (bool): 是否设置可执行位。

    Returns:
        str: 写入的路径。
    """
    commands = [_dylib(name) for name in dependencies]
    commands.extend(_rpath(value) for value in rpaths)
    body = b"".join(commands)
    data = (b"\xcf\xfa\xed\xfe" + struct.pack(
        "<IIIIIII", arch, 3, filetype, len(commands), len(body), 0, 0)
        + body)
    with open(path, "wb") as stream:
        stream.write(data)
    if executable:
        import os
        os.chmod(path, 0o755)
    return path
