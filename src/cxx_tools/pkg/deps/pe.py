# -*- coding: utf-8 -*-
"""PE（Windows exe/dll）检查与导入表解析的内部实现。

纯 Python 标准库解析 PE 头和导入表，不依赖 objdump/ldd 等外部工具；依赖
收集、架构识别与预编译入口校验共用这一份实现。只读取需要的数据，不把整个
文件载入内存。
"""

import os
import struct

from ...common import host
from ..errors import PackError
from ...common.log import warn

_DOS_MAGIC = b"MZ"
_PE_MAGIC = b"PE\0\0"
_PE32_MAGIC = 0x10B
_PE32_PLUS_MAGIC = 0x20B

# OptionalHeader 之后是数据目录；导入表是 1 号目录（每个目录项 8 字节）。
_PE32_DIRECTORIES_OFFSET = 96
_PE32_PLUS_DIRECTORIES_OFFSET = 112
_IMPORT_DIRECTORY_OFFSET = 8
# 延迟加载导入表是 13 号目录：描述符 32 字节，DLL 名 RVA 在 +4。
_DELAY_IMPORT_DIRECTORY_OFFSET = 13 * 8
_DELAY_DESCRIPTOR_SIZE = 32
_DELAY_NAME_OFFSET = 4
_MAX_IMPORT_DESCRIPTORS = 4096
_MAX_DLL_NAME = 255

# Machine → 包名里的架构标识；未识别的机器返回 unknown。
_MACHINE_MAP = {
    0x8664: "win64",        # IMAGE_FILE_MACHINE_AMD64
    0x014C: "win32",        # IMAGE_FILE_MACHINE_I386
    0xAA64: "winarm64",     # IMAGE_FILE_MACHINE_ARM64
    0x01C4: "winarm32",     # IMAGE_FILE_MACHINE_ARMNT
}

# Windows 自带、不随包分发的 DLL：api-ms-*/ext-ms-* 是 API Set 虚拟名，
# 由系统加载器解析；其余是常见系统组件。
_SYSTEM_DLL_PREFIXES = ("api-ms-win-", "ext-ms-")
_SYSTEM_DLL_NAMES = frozenset((
    "ntdll.dll", "kernel32.dll", "kernelbase.dll", "user32.dll", "gdi32.dll",
    "gdiplus.dll", "msimg32.dll", "opengl32.dll", "glu32.dll", "advapi32.dll",
    "shell32.dll", "shlwapi.dll", "comctl32.dll", "comdlg32.dll", "ole32.dll",
    "oleaut32.dll", "oleacc.dll", "rpcrt4.dll", "version.dll", "ws2_32.dll",
    "wsock32.dll", "mswsock.dll", "iphlpapi.dll", "dnsapi.dll", "winhttp.dll",
    "wininet.dll", "wldap32.dll", "crypt32.dll", "bcrypt.dll", "ncrypt.dll",
    "secur32.dll", "userenv.dll", "netapi32.dll", "wtsapi32.dll", "psapi.dll",
    "powrprof.dll", "setupapi.dll", "cfgmgr32.dll", "cabinet.dll", "winmm.dll",
    "imm32.dll", "msacm32.dll", "avrt.dll", "dsound.dll", "dinput8.dll",
    "hid.dll", "uxtheme.dll", "dwmapi.dll", "windowscodecs.dll", "propsys.dll",
    "uiautomationcore.dll", "d3d9.dll", "d3d10.dll", "d3d11.dll", "d3d12.dll",
    "dxgi.dll", "d3dcompiler_47.dll", "dwrite.dll", "d2d1.dll", "shcore.dll",
    "mfplat.dll", "mf.dll", "mfreadwrite.dll", "evr.dll", "ksuser.dll",
    "wintrust.dll", "dbghelp.dll", "imagehlp.dll", "pdh.dll", "normaliz.dll",
    "msvcrt.dll", "ucrtbase.dll", "msvcp140.dll", "msvcp140_1.dll",
    "msvcp140_2.dll", "vcruntime140.dll", "vcruntime140_1.dll",
    "concrt140.dll", "win32u.dll", "dcomp.dll", "mscms.dll",
    # MSYS2 Qt6 常见系统依赖（Windows 10/11 自带）：
    "authz.dll", "mpr.dll", "usp10.dll", "bcryptprimitives.dll",
    "credui.dll", "davclnt.dll", "netutils.dll", "sechost.dll",
    "sspicli.dll", "cryptsp.dll", "ntmarta.dll", "samcli.dll",
    "profapi.dll", "devobj.dll", "coremessaging.dll", "wintypes.dll",
))


def is_pe(path):
    """判断文件是否是 PE 文件（DOS 头 + PE 签名）。

    Args:
        path (str): 待检查的文件路径。

    Returns:
        bool: 是 PE 返回 True；文件不存在或读不到时返回 False。
    """
    try:
        with open(path, "rb") as stream:
            header = stream.read(0x40)
            return _has_pe_signature(stream, header)
    except OSError:
        return False


def machine_arch(path):
    """读取 PE 文件的机器类型并转换为包名使用的架构标识。

    Args:
        path (str): PE 文件路径。

    Returns:
        str: ``win64`` / ``win32`` / ``winarm64`` / ``winarm32``；无法识别
            时返回 ``unknown``。
    """
    try:
        with open(path, "rb") as stream:
            header = stream.read(0x40)
            if not _has_pe_signature(stream, header):
                return "unknown"
            pe_offset = struct.unpack_from("<I", header, 0x3C)[0]
            stream.seek(pe_offset + 4)
            coff = stream.read(20)
    except OSError:
        return "unknown"
    if len(coff) < 2:
        return "unknown"
    machine = struct.unpack_from("<H", coff, 0)[0]
    return _MACHINE_MAP.get(machine, "unknown")


def read_imports(path):
    """读取 PE 导入表（含 delay-load 导入表）里的 DLL 名称列表。

    解析遇到结构性异常（导入目录/导入名 RVA 映射不到文件数据）时不会静默
    放弃：写一条 warning 并返回已解析到的名字，让上层知道依赖可能不全。
    delay-load 导入的 DLL 与普通导入同样会在运行时被加载，因此一并返回；
    名称按大小写不敏感去重并保持首次出现的顺序。

    Args:
        path (str): PE 文件路径。

    Returns:
        list[str]: 导入表里出现的 DLL 文件名（保持文件里的顺序）；文件不是
        合法 PE 或没有导入表时返回空列表。

    Raises:
        PackError: PE 结构损坏或读取失败（截断、导入表结构非法）。
    """
    try:
        with open(path, "rb") as stream:
            header = stream.read(0x40)
            if not _has_pe_signature(stream, header):
                return []
            pe_offset = struct.unpack_from("<I", header, 0x3C)[0]
            stream.seek(pe_offset + 4)
            coff = _read_exact(stream, 20, path)
            section_count = struct.unpack_from("<H", coff, 2)[0]
            optional_size = struct.unpack_from("<H", coff, 16)[0]
            stream.seek(pe_offset + 24)
            optional = _read_exact(stream, optional_size, path)
            directories = _directories_offset(optional)
            if directories is None:
                warn("cannot parse PE file %s: unknown optional header magic"
                     % path)
                return []
            if len(optional) < directories + _IMPORT_DIRECTORY_OFFSET + 8:
                warn("cannot parse PE file %s: truncated optional header"
                     % path)
                return []
            import_rva, import_size = struct.unpack_from(
                "<II", optional, directories + _IMPORT_DIRECTORY_OFFSET)
            stream.seek(pe_offset + 24 + optional_size)
            section_table = _read_exact(stream, 40 * section_count, path)
            sections = _parse_sections(section_table, section_count)
            # 导入目录 RVA 为 0 只表示没有普通导入表，不表示没有 delay-load
            # 导入表：只有 delay-load 依赖的 PE（例如可选功能插件）同样要
            # 收集，否则目标机触发延迟加载时缺 DLL。
            names = []
            if import_rva:
                names = _read_import_descriptors(
                    stream, sections, import_rva, import_size, path)
            # 延迟加载（delay-load）的 DLL 在运行时才加载，但打包时同样要
            # 随包提供，否则目标机触发延迟加载时会缺 DLL。
            names.extend(_read_delay_import_descriptors(
                stream, optional, directories, sections, path))
            return _dedupe_names(names)
    except struct.error as exc:
        raise PackError("cannot parse PE file %s: %s" % (path, exc))
    except OSError as exc:
        raise PackError("cannot read PE file %s: %s" % (path, exc))


def is_system_dll(name):
    """判断导入的 DLL 是否属于 Windows 系统组件（不随包分发）。

    判定规则（任一命中即视为系统 DLL）：

    1. ``api-ms-win-*/ext-ms-*`` 前缀：API Set 虚拟名，由系统加载器解析。
    2. ``System32/<name>`` 存在——这是主判据：Windows 自带的 DLL 随系统版本
       变化，静态白名单列不全。System32 只在 Windows 上从进程环境
       ``SystemRoot``/``windir`` 定位，POSIX 上不查询文件系统。
    3. 静态白名单兜底：非 Windows 宿主或 System32 不可读时仍能识别常见
       系统 DLL。

    Args:
        name (str): DLL 文件名（大小写不敏感，可带路径）。

    Returns:
        bool: 系统 DLL 返回 True。
    """
    lowered = os.path.basename(str(name).replace("\\", "/")).strip().lower()
    if not lowered:
        return False
    for prefix in _SYSTEM_DLL_PREFIXES:
        if lowered.startswith(prefix):
            return True
    system32 = _system32_directory()
    if system32 and os.path.isfile(os.path.join(system32, lowered)):
        return True
    return lowered in _SYSTEM_DLL_NAMES


def _system32_directory():
    """返回本次判定使用的 ``System32`` 目录。

    Returns:
        str: System32 目录路径；非 Windows 或环境未给出 Windows 根目录时
        返回空字符串。
    """
    if not host.is_windows():
        return ""
    system_root = (os.environ.get("SystemRoot") or
                   os.environ.get("windir") or "")
    if not system_root:
        return ""
    return os.path.join(system_root, "System32")


def _has_pe_signature(stream, header):
    """检查 DOS 头之后是否存在 PE 签名。

    Args:
        stream: 已打开的二进制文件对象（当前位于文件开头）。
        header (bytes): 已读取的 DOS 头（64 字节）。

    Returns:
        bool: PE 签名存在时返回 True。
    """
    if len(header) < 0x40 or header[:2] != _DOS_MAGIC:
        return False
    pe_offset = struct.unpack_from("<I", header, 0x3C)[0]
    stream.seek(pe_offset)
    return stream.read(4) == _PE_MAGIC


def _directories_offset(optional):
    """返回 OptionalHeader 中数据目录的起始偏移。

    Args:
        optional (bytes): OptionalHeader 字节。

    Returns:
        int: 数据目录偏移；不是已知 PE32/PE32+ 时返回 None。
    """
    if len(optional) < 2:
        return None
    magic = struct.unpack_from("<H", optional, 0)[0]
    if magic == _PE32_PLUS_MAGIC:
        return _PE32_PLUS_DIRECTORIES_OFFSET
    if magic == _PE32_MAGIC:
        return _PE32_DIRECTORIES_OFFSET
    return None


def _parse_sections(section_table, section_count):
    """解析节表，返回 ``(VirtualAddress, VirtualSize, SizeOfRawData,
    PointerToRawData)`` 元组列表。

    Args:
        section_table (bytes): 节表原始字节。
        section_count (int): 节数量。

    Returns:
        list[tuple[int, int, int, int]]: 每个节的布局信息。
    """
    sections = []
    for index in range(section_count):
        entry = section_table[index * 40:(index + 1) * 40]
        if len(entry) < 40:
            break
        virtual_size, virtual_address, raw_size, raw_pointer = (
            struct.unpack_from("<IIII", entry, 8))
        sections.append(
            (virtual_address, virtual_size, raw_size, raw_pointer))
    return sections


def _file_region(sections, rva):
    """把 RVA 映射为文件偏移与所在节剩余的可读字节数。

    Args:
        sections (list[tuple[int, int, int, int]]): 节布局信息。
        rva (int): 相对虚拟地址。

    Returns:
        tuple[int, int] | None: ``(文件偏移, 从该点起到本节可读末尾的字节数)``；
            RVA 不在任何节的可读原始数据内时返回 None。
    """
    for virtual_address, virtual_size, raw_size, raw_pointer in sections:
        span = virtual_size if virtual_size > raw_size else raw_size
        if virtual_address <= rva < virtual_address + span:
            offset = rva - virtual_address
            if offset >= raw_size:
                return None
            return raw_pointer + offset, raw_size - offset
    return None


def _file_offset(sections, rva):
    """把 RVA 映射为文件偏移。

    Args:
        sections (list[tuple[int, int, int, int]]): 节布局信息。
        rva (int): 相对虚拟地址。

    Returns:
        int: 文件偏移；RVA 不在任何节内时返回 None。
    """
    region = _file_region(sections, rva)
    return region[0] if region is not None else None


def _read_descriptor_names(stream, sections, descriptor_offset, size,
                           name_offset, label, path, limit,
                           truncation_is_error, size_hint=None):
    """遍历导入描述符表并读出 DLL 名称。

    普通导入表与 delay-load 导入表结构相同（描述符大小、DLL 名 RVA 偏移
    不同），遍历/截断/告警逻辑只有这一份：``label`` 决定告警文案里的表名，
    ``truncation_is_error`` 决定描述符被截断是抛错还是告警后返回已解析结果。

    数据目录里的 ``Size``（``size_hint``）只作提示，不作硬上限：畸形/被
    packer 改写的 PE 可能把它报小，按它截断会静默漏收依赖。遍历以全零终止
    描述符、所在节边界（由 ``limit`` 折算）为准；越过 ``size_hint`` 或到
    边界仍未见终止符时告警。

    Args:
        stream: 已打开的二进制文件对象。
        sections (list[tuple[int, int, int, int]]): 节布局信息。
        descriptor_offset (int): 描述符表的文件偏移。
        size (int): 单个描述符的字节数。
        name_offset (int): DLL 名 RVA 在描述符内的偏移。
        label (str): 告警文案里的表名（``import`` / ``delay import``）。
        path (str): 文件路径，用于告警/报错。
        limit (int): 最多遍历的描述符数量（已按节边界折算）。
        truncation_is_error (bool): 描述符被截断时抛 :class:`PackError`
            （普通导入表）还是告警并停止（delay-load 表）。
        size_hint (int): 数据目录声明的字节数；仅用于告警，0 表示未知。

    Returns:
        list[str]: DLL 文件名列表。

    Raises:
        PackError: ``truncation_is_error`` 为真且描述符被截断。
    """
    if limit < 1:
        warn("cannot read Windows %s table in %s (no room for a descriptor); "
             "dependencies may be missing" % (label, path))
        return []
    names = []
    for index in range(limit):
        if size_hint and (index + 1) * size > size_hint:
            warn("Windows %s table in %s is larger than its data directory "
                 "Size (%d bytes); reading until a null descriptor or the end "
                 "of the section; dependencies may be incomplete"
                 % (label, path, size_hint))
            size_hint = None
        stream.seek(descriptor_offset + index * size)
        if truncation_is_error:
            descriptor = _read_exact(stream, size, path)
        else:
            descriptor = stream.read(size)
            if len(descriptor) < size:
                warn("truncated Windows %s table in %s; dependencies "
                     "may be missing" % (label, path))
                break
        if descriptor == b"\0" * size:
            return names
        name_rva = struct.unpack_from("<I", descriptor, name_offset)[0]
        if not name_rva:
            continue
        name = _read_dll_name(stream, sections, name_rva)
        if name is None:
            warn("cannot locate Windows %s name #%d in %s; dependencies "
                 "may be missing" % (label, index, path))
            continue
        if not name:
            warn("cannot read Windows %s name #%d (truncated) in %s; "
                 "dependencies may be missing" % (label, index, path))
            continue
        names.append(name)
    warn("Windows %s table in %s has no null terminator before the end of "
         "its section; dependencies may be missing" % (label, path))
    return names


def _read_import_descriptors(stream, sections, import_rva, import_size, path):
    """遍历导入描述符并读出 DLL 名称。

    ``SizeOfImportDirectory`` 不可信（可能被畸形/加壳 PE 报小），只按全零
    描述符与所在节边界终止遍历；越过声明的大小时告警。

    Args:
        stream: 已打开的二进制文件对象。
        sections (list[tuple[int, int, int, int]]): 节布局信息。
        import_rva (int): 导入表 RVA。
        import_size (int): 导入表大小（数据目录声明值，仅作提示）。
        path (str): 文件路径，用于报错。

    Returns:
        list[str]: DLL 文件名列表。

    Raises:
        PackError: 导入表结构损坏。
    """
    region = _file_region(sections, import_rva)
    if region is None:
        warn("cannot locate Windows import directory in %s (rva=0x%x); "
             "dependencies may be missing" % (path, import_rva))
        return []
    descriptor_offset, available = region
    limit = min(_MAX_IMPORT_DESCRIPTORS, available // 20)
    return _read_descriptor_names(
        stream, sections, descriptor_offset, 20, 12, "import", path, limit,
        truncation_is_error=True, size_hint=import_size)


def _read_dll_name(stream, sections, name_rva):
    """读取以 NUL 结尾的 DLL 名称。

    Args:
        stream: 已打开的二进制文件对象。
        sections (list[tuple[int, int, int, int]]): 节布局信息。
        name_rva (int): DLL 名称的 RVA。

    Returns:
        str or None: 读取到的名称；RVA 映射不到文件数据时返回 None；
            名称没有以 NUL 结束（截断）时返回空字符串。
    """
    name_offset = _file_offset(sections, name_rva)
    if name_offset is None:
        return None
    stream.seek(name_offset)
    raw = b""
    while len(raw) < _MAX_DLL_NAME:
        char = stream.read(1)
        if not char:
            return ""
        if char == b"\0":
            return raw.decode("ascii", "replace") if raw else ""
        raw += char
    return ""


def _read_delay_import_descriptors(stream, optional, directories, sections,
                                   path):
    """读取 delay-load 导入表里的 DLL 名称。

    延迟导入目录是可选的：目录不存在、RVA 映射不到文件数据或描述符表被
    截断时只告警并返回已解析到的部分，不影响普通导入表的结果。

    Args:
        stream: 已打开的二进制文件对象。
        optional (bytes): OptionalHeader 字节。
        directories (int): OptionalHeader 中数据目录的起始偏移。
        sections (list[tuple[int, int, int, int]]): 节布局信息。
        path (str): 文件路径，用于告警。

    Returns:
        list[str]: delay-load 的 DLL 文件名列表。
    """
    if len(optional) < (
            directories + _DELAY_IMPORT_DIRECTORY_OFFSET + 8):
        return []
    delay_rva, delay_size = struct.unpack_from(
        "<II", optional, directories + _DELAY_IMPORT_DIRECTORY_OFFSET)
    if not delay_rva:
        return []
    region = _file_region(sections, delay_rva)
    if region is None:
        warn("cannot locate Windows delay import directory in %s "
             "(rva=0x%x); dependencies may be missing" % (path, delay_rva))
        return []
    descriptor_offset, available = region
    limit = min(_MAX_IMPORT_DESCRIPTORS, available // _DELAY_DESCRIPTOR_SIZE)
    return _read_descriptor_names(
        stream, sections, descriptor_offset, _DELAY_DESCRIPTOR_SIZE,
        _DELAY_NAME_OFFSET, "delay import", path, limit,
        truncation_is_error=False, size_hint=delay_size)


def _dedupe_names(names):
    """按大小写不敏感去重，保留首次出现的顺序。

    Args:
        names (list[str]): DLL 文件名列表。

    Returns:
        list[str]: 去重后的列表。
    """
    seen = set()
    result = []
    for name in names:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(name)
    return result


def _read_exact(stream, size, path):
    """读取固定长度的字节。

    Args:
        stream: 已打开的二进制文件对象。
        size (int): 期望读取的字节数。
        path (str): 文件路径，用于报错。

    Returns:
        bytes: 读取到的字节。

    Raises:
        PackError: 文件在该位置被截断。
    """
    data = stream.read(size)
    if len(data) != size:
        raise PackError("truncated PE file: %s" % path)
    return data


def import_basename(name):
    """返回导入名的规范形式（只保留文件名部分）。

    Args:
        name (str): 导入表里的 DLL 名称。

    Returns:
        str: 去掉可能存在的路径部分后的文件名。
    """
    return os.path.basename(str(name).replace("\\", "/"))


def is_pe_executable(path):
    """判断 PE 是否是 EXE 而不是 DLL。

    Args:
        path (str): PE 文件路径。

    Returns:
        bool: COFF 头未设置 ``IMAGE_FILE_DLL`` 时返回 True。
    """
    try:
        with open(path, "rb") as stream:
            header = stream.read(0x40)
            if not _has_pe_signature(stream, header):
                return False
            pe_offset = struct.unpack_from("<I", header, 0x3C)[0]
            stream.seek(pe_offset + 4)
            coff = stream.read(20)
    except (OSError, struct.error):
        return False
    if len(coff) < 20:
        return False
    characteristics = struct.unpack_from("<H", coff, 18)[0]
    return not (characteristics & 0x2000)      # IMAGE_FILE_DLL
