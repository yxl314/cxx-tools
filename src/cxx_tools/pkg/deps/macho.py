# -*- coding: utf-8 -*-
"""Mach-O（macOS 可执行文件/动态库）检查与依赖解析。

纯 Python 标准库解析，不依赖 ``otool``：依赖收集、架构识别与预编译入口
校验共用同一份实现。只读取需要的头部/load command，不把整个二进制载入
内存；损坏或截断的文件返回 None/空列表，不在解析层抛异常。

支持的形态：

* thin Mach-O：32/64 位、大小端；
* fat/universal：按宿主架构挑选 slice，宿主架构不在 fat 里时取第一个；
* 依赖 load command：``LC_LOAD_DYLIB``、``LC_LOAD_WEAK_DYLIB``、
  ``LC_REEXPORT_DYLIB``、``LC_LOAD_UPWARD_DYLIB``、``LC_LAZY_LOAD_DYLIB``；
* ``LC_RPATH``。

第三方 ``.framework`` 只解析路径；是否整包复制由依赖收集器决定。
"""

import os
import platform
import struct


# thin magic → (是否 64 位, 字节序)。magic 按文件字节顺序排列。
_THIN_MAGIC = {
    b"\xce\xfa\xed\xfe": (False, "<"),
    b"\xfe\xed\xfa\xce": (False, ">"),
    b"\xcf\xfa\xed\xfe": (True, "<"),
    b"\xfe\xed\xfa\xcf": (True, ">"),
}

_FAT_MAGIC = b"\xca\xfe\xba\xbe"
_FAT_MAGIC_64 = b"\xca\xfe\xba\xbf"
_FAT_CIGAM = b"\xbe\xba\xfe\xca"
_FAT_CIGAM_64 = b"\xbf\xba\xfe\xca"

# Mach-O header 的 filetype。
MH_EXECUTE = 2

# CPU type → 包架构名。``arm64e`` 不是独立的 cputype，而是 ``CPU_TYPE_ARM64``
# 的 cpusubtype（``CPU_SUBTYPE_ARM64E``）；0x0200000C 是 watchOS 的
# ``CPU_TYPE_ARM64_32``（ILP32），包架构名应为 ``arm64_32``。
_CPU_ARCH = {
    7: "i386",
    0x01000007: "x86_64",
    12: "arm",
    0x0100000C: "arm64",
    0x0200000C: "arm64_32",
}

# load command 常量；``LC_REQ_DYLD`` 位只表示"加载器必须认识"，比较前去
# 掉即可，不另建一张高位表。
_LC_REQ_DYLD = 0x80000000
LC_LOAD_DYLIB = 0x0C
LC_LOAD_WEAK_DYLIB = 0x18
LC_REEXPORT_DYLIB = 0x1F
LC_LAZY_LOAD_DYLIB = 0x20
LC_LOAD_UPWARD_DYLIB = 0x23
LC_RPATH = 0x1C

_DYLIB_COMMANDS = frozenset((
    LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB,
    LC_LAZY_LOAD_DYLIB, LC_LOAD_UPWARD_DYLIB,
))

_HEADER_SIZE = {False: 28, True: 32}
_FAT_ARCH_SIZE = 20
_FAT_ARCH64_SIZE = 32
_MAX_LOAD_COMMANDS = 100000
_MAX_LOAD_COMMAND_BYTES = 16 * 1024 * 1024


def _fat_layout(magic):
    """返回 fat 头的字节序与 arch 项大小。

    4 种 fat magic 都要支持：大端 ``FAT_MAGIC``/``FAT_MAGIC_64`` 与小端
    （CIGAM）变体；64 位头的 arch 项是 32 字节，32 位头是 20 字节。

    Args:
        magic (bytes): 文件开头的 4 字节。

    Returns:
        tuple[str, int] | None: ``(字节序, 单个 arch 项字节数)``；不是 fat
        magic 时返回 None。
    """
    if magic in (_FAT_MAGIC, _FAT_MAGIC_64):
        order = ">"
    elif magic in (_FAT_CIGAM, _FAT_CIGAM_64):
        order = "<"
    else:
        return None
    entry_size = (_FAT_ARCH64_SIZE
                  if magic in (_FAT_MAGIC_64, _FAT_CIGAM_64)
                  else _FAT_ARCH_SIZE)
    return order, entry_size


class MachOInfo(object):
    """一个 Mach-O slice 的解析结果。

    Attributes:
        arch (str): 规范化架构名（x86_64/arm64/arm64_32/i386/arm）。
        filetype (int): Mach-O filetype，例如 ``2``（可执行）或 ``6``
            （动态库）。
        dependencies (tuple[str, ...]): 依赖的 install name，按 load command
            顺序去重。
        rpaths (tuple[str, ...]): ``LC_RPATH`` 中的搜索路径。
    """

    __slots__ = ("arch", "filetype", "dependencies", "rpaths")

    def __init__(self, arch, filetype, dependencies, rpaths):
        """保存解析结果。"""
        self.arch = arch
        self.filetype = filetype
        self.dependencies = tuple(dependencies)
        self.rpaths = tuple(rpaths)


def _read_at(path, offset, size):
    """从文件指定偏移读取最多 ``size`` 字节。"""
    with open(path, "rb") as stream:
        stream.seek(offset)
        return stream.read(size)


def _cstring(blob, start, limit):
    """从 blob 的 ``[start, limit)`` 中读取 NUL 结尾字符串。"""
    if start < 0 or start >= limit or start >= len(blob):
        return ""
    end = blob.find(b"\0", start, min(limit, len(blob)))
    if end < 0:
        end = min(limit, len(blob))
    return blob[start:end].decode("utf-8", "replace")


def _parse_thin(path, offset):
    """解析从 ``offset`` 开始的 thin Mach-O；失败返回 None。"""
    header = _read_at(path, offset, _HEADER_SIZE[True])
    if len(header) < 4:
        return None
    magic = header[:4]
    if magic not in _THIN_MAGIC:
        return None
    is_64, order = _THIN_MAGIC[magic]
    header_size = _HEADER_SIZE[is_64]
    if len(header) < header_size:
        return None
    try:
        cputype, _subtype, filetype, ncmds, sizeofcmds = struct.unpack_from(
            order + "IIIII", header, 4)
    except struct.error:
        return None
    if ncmds > _MAX_LOAD_COMMANDS or sizeofcmds > _MAX_LOAD_COMMAND_BYTES:
        return None
    blob = _read_at(path, offset + header_size, sizeofcmds)
    if len(blob) < sizeofcmds:
        return None
    dependencies = []
    rpaths = []
    position = 0
    for _index in range(ncmds):
        if position + 8 > len(blob):
            break
        try:
            command, size = struct.unpack_from(
                order + "II", blob, position)
        except struct.error:
            break
        if size < 8 or position + size > len(blob):
            break
        base = command & ~_LC_REQ_DYLD
        if base in _DYLIB_COMMANDS:
            if size >= 12:
                name_offset = struct.unpack_from(
                    order + "I", blob, position + 8)[0]
                value = _cstring(blob, position + name_offset,
                                 position + size)
                if value and value not in dependencies:
                    dependencies.append(value)
        elif base == LC_RPATH and size >= 12:
            path_offset = struct.unpack_from(
                order + "I", blob, position + 8)[0]
            value = _cstring(blob, position + path_offset, position + size)
            if value and value not in rpaths:
                rpaths.append(value)
        position += size
    return MachOInfo(_CPU_ARCH.get(cputype, "unknown"), filetype,
                     dependencies, rpaths)


def _host_arch():
    """返回当前宿主架构的 Mach-O CPU type 名称。"""
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    return machine


def _fat_slice(path):
    """解析 fat 头，返回要读取的 slice 文件偏移或 None。"""
    header = _read_at(path, 0, 8)
    if len(header) < 8:
        return None
    layout = _fat_layout(header[:4])
    if layout is None:
        return None
    # fat 头按大端存储；CIGAM 是它的字节序变体。
    order, entry_size = layout
    count = struct.unpack_from(order + "I", header, 4)[0]
    if count == 0 or count > 64:
        return None
    table = _read_at(path, 8, count * entry_size)
    if len(table) < count * entry_size:
        return None
    try:
        file_size = os.path.getsize(path)
    except OSError:
        return None
    host = _host_arch()
    fallback = None
    for index in range(count):
        base = index * entry_size
        try:
            if entry_size == _FAT_ARCH64_SIZE:
                cputype, _subtype, offset, size, _align, _reserved = (
                    struct.unpack_from(order + "IIQQII", table, base))
            else:
                cputype, _subtype, offset, size, _align = (
                    struct.unpack_from(order + "IIIII", table, base))
        except struct.error:
            break
        # 截断/恶意 fat 头可能给出越过文件尾的 slice；偏移 0 也会把 fat
        # 头自身当 thin Mach-O。两种都跳过，避免 seek 到任意位置。
        if offset <= 0 or size <= 0 or offset + size > file_size:
            continue
        arch = _CPU_ARCH.get(cputype, "unknown")
        if arch == host:
            return offset
        if arch != "unknown" and fallback is None:
            fallback = offset
    return fallback


def macho_info(path):
    """解析 Mach-O 文件，返回 :class:`MachOInfo` 或 None。

    Args:
        path (str): 文件路径。

    Returns:
        MachOInfo | None: 无法识别/读取/解析时返回 None。
    """
    try:
        header = _read_at(path, 0, 4)
        if header in _THIN_MAGIC:
            return _parse_thin(path, 0)
        if _fat_layout(header) is not None:
            selected = _fat_slice(path)
            if selected is None:
                return None
            return _parse_thin(path, selected)
    except (OSError, struct.error):
        return None
    return None


def is_macho(path):
    """判断文件是否是 thin/fat Mach-O。"""
    try:
        with open(path, "rb") as stream:
            magic = stream.read(4)
    except OSError:
        return False
    return magic in _THIN_MAGIC or _fat_layout(magic) is not None


def macho_architectures(path):
    """返回 Mach-O 包含的架构集合（fat 二进制可能有多个）。

    Args:
        path (str): 文件路径。

    Returns:
        tuple[str, ...]: 去重后的架构名；无法识别时为空元组。
    """
    try:
        header = _read_at(path, 0, 8)
    except OSError:
        return ()
    if len(header) < 4:
        return ()
    magic = header[:4]
    if magic in _THIN_MAGIC:
        info = macho_info(path)
        return (info.arch,) if info is not None else ()
    layout = _fat_layout(magic)
    if layout is None:
        return ()
    order, entry_size = layout
    try:
        count = struct.unpack_from(order + "I", header, 4)[0]
    except struct.error:
        return ()
    if count == 0 or count > 64:
        return ()
    try:
        table = _read_at(path, 8, count * entry_size)
    except OSError:
        return ()
    if len(table) < count * entry_size:
        return ()
    result = []
    for index in range(count):
        base = index * entry_size
        try:
            cputype = struct.unpack_from(order + "I", table, base)[0]
        except struct.error:
            continue
        arch = _CPU_ARCH.get(cputype)
        if arch and arch not in result:
            result.append(arch)
    return tuple(result)


def macho_arch(path):
    """返回 Mach-O 的架构名；无法识别时返回 ``unknown``。"""
    info = macho_info(path)
    return info.arch if info is not None else "unknown"


def is_macho_executable(path):
    """判断文件是否是 Mach-O 可执行程序（MH_EXECUTE）。

    与 :func:`is_elf_executable` 一样要求 POSIX 可执行位，避免把数据文件
    当成入口。
    """
    if not os.access(path, os.X_OK):
        return False
    info = macho_info(path)
    return info is not None and info.filetype == MH_EXECUTE
