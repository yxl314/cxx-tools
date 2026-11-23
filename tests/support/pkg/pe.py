# -*- coding: utf-8 -*-
"""构造最小 PE 文件的测试辅助。

Windows 逻辑的测试不提交二进制大文件，也不要求测试机有 Windows 工具链：
直接拼出 PE 头和导入表就够了。
"""

import struct

from tests.support.pkg.fs import ensure_parent, write_bytes


def build_pe(imports, machine=0x8664, pe32_plus=True, optional_magic=None,
             optional_size=None, import_rva=None, truncate_after=None,
             delay_imports=()):
    """构造一个只含导入表的最小 PE 文件字节。

    Args:
        imports (list[str]): 导入表里的 DLL 名。
        machine (int): COFF Machine 字段（默认 AMD64）。
        pe32_plus (bool): True 构造 PE32+，False 构造 PE32。
        optional_magic (int): 覆盖 OptionalHeader magic（造畸形文件）。
        optional_size (int): 覆盖 COFF 里记录的 OptionalHeader 大小。
        import_rva (int): 覆盖导入目录 RVA；0 表示没有导入目录。
        truncate_after (int): 只返回前 N 字节（造截断文件）。
        delay_imports (iterable[str]): delay-load 导入表里的 DLL 名。

    Returns:
        bytes: 合法的 PE 文件内容。
    """
    delay_imports = tuple(delay_imports)
    import_table_size = 20 * (len(imports) + 1)
    delay_table_size = (32 * (len(delay_imports) + 1)
                        if delay_imports else 0)
    names_blob = b""
    name_rva = (0x1000 + import_table_size + delay_table_size)
    descriptors = []
    for item in imports:
        raw = item.encode("ascii")
        descriptors.append(struct.pack("<IIIII", 0, 0, 0, name_rva, 0))
        names_blob += raw + b"\0"
        name_rva += len(raw) + 1
    delay_descriptors = []
    for item in delay_imports:
        raw = item.encode("ascii")
        delay_descriptors.append(struct.pack(
            "<IIIIIIII", 0, name_rva, 0, 0, 0, 0, 0, 0))
        names_blob += raw + b"\0"
        name_rva += len(raw) + 1
    section = (b"".join(descriptors) + b"\0" * 20 +
               b"".join(delay_descriptors) +
               (b"\0" * 32 if delay_imports else b"") + names_blob)

    headers_size = 0x400
    alignment = 0x200
    raw_size = (len(section) + alignment - 1) // alignment * alignment
    full_optional_size = 240 if pe32_plus else 224
    declared_size = (full_optional_size if optional_size is None
                     else optional_size)
    optional = bytearray(full_optional_size)
    struct.pack_into("<H", optional, 0,
                     optional_magic if optional_magic is not None
                     else (0x20B if pe32_plus else 0x10B))
    directories = 112 if pe32_plus else 96
    struct.pack_into("<I", optional, directories - 4, 16)
    struct.pack_into("<II", optional, directories + 8,
                     import_rva if import_rva is not None else 0x1000,
                     20 * (len(imports) + 1))
    if delay_imports:
        struct.pack_into("<II", optional,
                         directories + 13 * 8,
                         0x1000 + import_table_size, delay_table_size)

    coff = struct.pack("<HHIIIHH", machine, 1, 0, 0, 0, declared_size, 0x0022)
    section_header = struct.pack(
        "<8sIIIIIIHHI", b".idata", len(section), 0x1000, raw_size,
        headers_size, 0, 0, 0, 0, 0x40000040)
    dos = bytearray(0x40)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)

    content = (bytes(dos) + b"PE\0\0" + coff + bytes(optional) +
               section_header)
    padding = b"\0" * (headers_size - len(content))
    payload = content + padding + section + b"\0" * (raw_size - len(section))
    if truncate_after is not None:
        return payload[:truncate_after]
    return payload


def write_pe(path, imports, machine=0x8664, pe32_plus=True,
             delay_imports=()):
    """把构造出来的 PE 写入文件并返回路径。

    Args:
        path (str): 目标文件路径。
        imports (list[str]): 导入表里的 DLL 名。
        machine (int): COFF Machine 字段。
        pe32_plus (bool): 是否构造 PE32+。
        delay_imports (iterable[str]): delay-load 导入表里的 DLL 名。

    Returns:
        str: 写入的文件路径。
    """
    ensure_parent(path)
    with open(path, "wb") as stream:
        stream.write(build_pe(imports, machine=machine,
                              pe32_plus=pe32_plus,
                              delay_imports=delay_imports))
    return path
