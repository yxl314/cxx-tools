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


def build_fat_macho(slices, is_64=False, big_endian=False):
    """构造 fat/universal Mach-O 字节串。

    支持 4 种 fat magic：大端 ``FAT_MAGIC``/``FAT_MAGIC_64`` 与小端
    （CIGAM）变体；64 位头的 arch 项是 32 字节。

    Args:
        slices (iterable[tuple[int, bytes]]): ``(cputype, thin Mach-O 字节)``
            列表，按顺序写入。
        is_64 (bool): True 使用 fat64 头。
        big_endian (bool): True 用大端 magic，False 用小端（CIGAM）变体。

    Returns:
        bytes: fat Mach-O 文件内容。
    """
    if big_endian:
        magic = b"\xca\xfe\xba\xbf" if is_64 else b"\xca\xfe\xba\xbe"
    else:
        magic = b"\xbf\xba\xfe\xca" if is_64 else b"\xbe\xba\xfe\xca"
    order = ">" if big_endian else "<"
    slices = list(slices)
    entry_size = 32 if is_64 else 20
    offset = 8 + len(slices) * entry_size
    table = b""
    payload = b""
    for cputype, data in slices:
        if is_64:
            table += struct.pack(order + "IIQQII", cputype, 0, offset,
                                 len(data), 0, 0)
        else:
            table += struct.pack(order + "IIIII", cputype, 0, offset,
                                 len(data), 0)
        payload += data
        offset += len(data)
    return magic + struct.pack(order + "I", len(slices)) + table + payload


def write_fat_macho(path, slices, is_64=False, big_endian=False,
                    executable=True):
    """写一个 fat/universal Mach-O 文件并返回路径。

    Args:
        path (str): 目标路径。
        slices (iterable[tuple[int, bytes]]): ``(cputype, thin Mach-O 字节)``。
        is_64 (bool): True 使用 fat64 头。
        big_endian (bool): True 用大端 magic。
        executable (bool): 是否设置可执行位。

    Returns:
        str: 写入的路径。
    """
    with open(path, "wb") as stream:
        stream.write(build_fat_macho(slices, is_64=is_64,
                                     big_endian=big_endian))
    if executable:
        import os
        os.chmod(path, 0o755)
    return path
