# -*- coding: utf-8 -*-
"""构造最小 ELF 文件的测试辅助。

``has_dynamic_section`` 自己解析 ELF 头与段表，不需要外部 readelf；测试用
这里拼出的字节直接验证解析逻辑，不依赖宿主上是否存在 /bin/sh 或 gcc。
"""

import os
import struct


ELF_MAGIC = b"\x7fELF"
SHT_DYNAMIC = 6
SHT_PROGBITS = 1


def _header64(dynamic=True, order="<"):
    """构造 64 位 ELF 头的公共前缀（magic、类别、字节序）。

    各构造器只负责打包自己关心的字段（段表、程序头、e_type 等），
    避免每个构造器都重复 magic/class/data 三行。

    Args:
        dynamic (bool): True 时返回的段类型为 SHT_DYNAMIC。
        order (str): ``struct`` 字节序；``>`` 表示大端。

    Returns:
        tuple[bytearray, int]: ``(header, section_type)``。
    """
    section_type = SHT_DYNAMIC if dynamic else SHT_PROGBITS
    header = bytearray(64)
    header[0:4] = ELF_MAGIC
    header[4] = 2                     # ELFCLASS64
    header[5] = 2 if order == ">" else 1
    return header, section_type


def _section_table_header64(dynamic=True, shnum=1):
    """构造带段表布局的 64 位小端 ELF 头（e_type=ET_EXEC）。

    Args:
        dynamic (bool): True 时返回的段类型为 SHT_DYNAMIC。
        shnum (int): e_shnum；0 表示使用扩展节索引。

    Returns:
        tuple[bytearray, int]: ``(header, section_type)``。
    """
    header, section_type = _header64(dynamic)
    struct.pack_into("<H", header, 16, 2)     # e_type = ET_EXEC
    struct.pack_into("<Q", header, 40, 64)    # e_shoff
    struct.pack_into("<H", header, 58, 64)    # e_shentsize
    struct.pack_into("<H", header, 60, shnum)  # e_shnum
    return header, section_type


def build_elf(dynamic=True):
    """构造一个只含一个段表项的 64 位小端 ELF 字节串。

    Args:
        dynamic (bool): True 时段类型为 SHT_DYNAMIC（有动态段），否则为
            SHT_PROGBITS（静态链接形态）。

    Returns:
        bytes: 合法的 ELF 文件内容。
    """
    header, section_type = _section_table_header64(dynamic)
    section = bytearray(64)
    struct.pack_into("<I", section, 4, section_type)
    return bytes(header) + bytes(section)


def write_elf(path, dynamic=True):
    """把构造出的 ELF 写入文件并返回路径。

    与真实构建产物一致，夹具默认带可执行位：``is_elf_executable`` 会把
    "有 ELF 结构但没有可执行位"判为非可执行程序，需要该分支的测试自行
    ``os.chmod``。

    Args:
        path (str): 目标文件路径。
        dynamic (bool): 是否包含动态段。

    Returns:
        str: 写入的文件路径。
    """
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(path, "wb") as stream:
        stream.write(build_elf(dynamic=dynamic))
    os.chmod(path, 0o755)
    return path


def build_elf32(dynamic=True, big_endian=False):
    """构造一个 32 位 ELF 字节串（用于覆盖 32 位段表解析分支）。

    Args:
        dynamic (bool): True 时段类型为 SHT_DYNAMIC。
        big_endian (bool): True 时按大端布局写入字段。

    Returns:
        bytes: ELF32 文件内容。
    """
    order = ">" if big_endian else "<"
    section_type = SHT_DYNAMIC if dynamic else SHT_PROGBITS
    header = bytearray(52)
    header[0:4] = ELF_MAGIC
    header[4] = 1                     # ELFCLASS32
    header[5] = 2 if big_endian else 1
    struct.pack_into(order + "H", header, 16, 2)  # e_type = ET_EXEC
    struct.pack_into(order + "I", header, 32, 52)    # e_shoff
    struct.pack_into(order + "H", header, 46, 40)    # e_shentsize
    struct.pack_into(order + "H", header, 48, 1)     # e_shnum
    section = bytearray(40)
    struct.pack_into(order + "I", section, 4, section_type)
    return bytes(header) + bytes(section)


def build_elf64_big_endian(dynamic=True):
    """构造一个 64 位大端 ELF 字节串（覆盖 ELF64 大端字段解析）。

    Args:
        dynamic (bool): True 时段类型为 SHT_DYNAMIC。

    Returns:
        bytes: ELF64 大端文件内容。
    """
    header, section_type = _header64(dynamic, order=">")
    struct.pack_into(">Q", header, 40, 64)    # e_shoff
    struct.pack_into(">H", header, 58, 64)    # e_shentsize
    struct.pack_into(">H", header, 60, 1)     # e_shnum
    section = bytearray(64)
    struct.pack_into(">I", section, 4, section_type)
    return bytes(header) + bytes(section)


def build_elf_extended_section_count(dynamic=True):
    """构造使用 ELF 扩展节索引、没有程序头的 64 位小端 ELF。

    ``e_shnum = 0``，真实节数放在 0 号节头的 ``sh_size`` 里（2 个节）：
    0 号是 SHT_NULL，1 号按 ``dynamic`` 决定类型。

    Args:
        dynamic (bool): True 时 1 号节类型为 SHT_DYNAMIC。

    Returns:
        bytes: 使用扩展节索引的 ELF 文件内容。
    """
    header, section_type = _section_table_header64(dynamic, shnum=0)
    first = bytearray(64)                     # 0 号节头：sh_type = SHT_NULL
    struct.pack_into("<Q", first, 32, 2)      # sh_size = 真实节数
    second = bytearray(64)
    struct.pack_into("<I", second, 4, section_type)
    return bytes(header) + bytes(first) + bytes(second)


def build_elf_with_program_headers(dynamic=True):
    """构造只有程序头、没有节表的 64 位小端 ELF（模拟 sstrip 裁剪）。

    Args:
        dynamic (bool): True 时程序头类型为 PT_DYNAMIC，否则为 PT_LOAD。

    Returns:
        bytes: 不含节表、含一个程序头的 ELF 文件内容。
    """
    program_type = 2 if dynamic else 1     # PT_DYNAMIC / PT_LOAD
    header, _ = _header64()
    struct.pack_into("<H", header, 16, 2)     # e_type = ET_EXEC
    struct.pack_into("<Q", header, 32, 64)    # e_phoff
    struct.pack_into("<H", header, 54, 56)    # e_phentsize
    struct.pack_into("<H", header, 56, 1)     # e_phnum
    program = bytearray(56)
    struct.pack_into("<I", program, 0, program_type)
    return bytes(header) + bytes(program)


def build_elf_huge_section_count():
    """构造声明了巨大段表项数/项大小的 ELF，用于验证读取按文件大小截断。

    Returns:
        bytes: 段表字段为 0xffff 的畸形 ELF 文件内容。
    """
    header, _ = _header64()
    struct.pack_into("<Q", header, 40, 64)    # e_shoff
    struct.pack_into("<H", header, 58, 0xFFFF)  # e_shentsize
    struct.pack_into("<H", header, 60, 0xFFFF)  # e_shnum
    return bytes(header)


def build_elf64_truncated_header():
    """构造 64 位 ELF 头被截断到 60 字节的输入。

    Returns:
        bytes: 声明为 ELFCLASS64 但不足 64 字节的文件内容。
    """
    header, _ = _header64()
    return bytes(header[:60])


def build_elf_with_section_table(shoff=0, shentsize=0, shnum=0, entry=None):
    """构造段表字段可定制的 ELF，用于覆盖边界分支。

    Args:
        shoff (int): 段表文件偏移。
        shentsize (int): 段表项大小。
        shnum (int): 段表项数量。
        entry (bytes): 段表内容；None 表示 64 字节全零。

    Returns:
        bytes: ELF 文件内容。
    """
    header, _ = _header64()
    struct.pack_into("<Q", header, 40, shoff)
    struct.pack_into("<H", header, 58, shentsize)
    struct.pack_into("<H", header, 60, shnum)
    body = entry if entry is not None else b"\0" * 64
    return bytes(header) + bytes(body)


# 程序头类型（与产品 deps/elf.py 的解析字段一致）。
PT_LOAD = 1
PT_DYNAMIC = 2
PT_INTERP = 3

# ELF 头 e_type。
ET_EXEC = 2
ET_DYN = 3


def build_elf_program(program_types=(PT_LOAD, PT_DYNAMIC), e_type=ET_DYN,
                      entry=0x401000):
    """构造带指定程序头类型的 64 位小端 ELF。

    用于覆盖 ``is_elf_executable``/``is_static_pie`` 这类按程序头分类的
    判定：静态 PIE 是 ET_DYN + PT_LOAD + PT_DYNAMIC、无 PT_INTERP、入口
    非零；普通 PIE 有 PT_INTERP；共享库入口为 0。

    Args:
        program_types (tuple[int]): 程序头类型列表。
        e_type (int): ELF 头 e_type（``ET_EXEC``/``ET_DYN``）。
        entry (int): 入口地址 ``e_entry``。

    Returns:
        bytes: ELF 文件内容。
    """
    header, _ = _header64()
    struct.pack_into("<H", header, 16, e_type)
    struct.pack_into("<Q", header, 24, entry)
    struct.pack_into("<Q", header, 32, 64)          # e_phoff
    struct.pack_into("<H", header, 54, 56)          # e_phentsize
    struct.pack_into("<H", header, 56, len(program_types))  # e_phnum
    body = bytearray()
    for program_type in program_types:
        program = bytearray(56)
        struct.pack_into("<I", program, 0, program_type)
        body += program
    return bytes(header) + bytes(body)


def build_static_pie():
    """构造静态 PIE 形态的 ELF：ET_DYN、无解释器、有入口与装载段。

    Returns:
        bytes: 静态 PIE 文件内容。
    """
    return build_elf_program((PT_LOAD, PT_DYNAMIC))


def build_pie():
    """构造普通 PIE 形态的 ELF：ET_DYN + PT_INTERP。

    Returns:
        bytes: 普通 PIE 文件内容。
    """
    return build_elf_program((PT_INTERP, PT_LOAD))


def build_shared_library():
    """构造共享库形态的 ELF：ET_DYN、无解释器、入口为 0。

    Returns:
        bytes: 共享库文件内容。
    """
    return build_elf_program((PT_LOAD, PT_DYNAMIC), entry=0)


def write_elf_bytes(path, data, executable=True):
    """把给定 ELF 字节串写入文件。

    Args:
        path (str): 目标文件路径。
        data (bytes): ELF 文件内容。
        executable (bool): 是否加可执行位。

    Returns:
        str: 写入的文件路径。
    """
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(path, "wb") as stream:
        stream.write(data)
    if executable:
        os.chmod(path, 0o755)
    return path
