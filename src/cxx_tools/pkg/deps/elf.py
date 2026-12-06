# -*- coding: utf-8 -*-
"""ELF 检查工具的内部实现，不属于公开 API。"""

import os

from ...common import host


# 目标架构在三套包格式里的名称：canonical 名 → (tar, deb, rpm)。ELF Machine
# 映射（本模块）与显式 ``[package].arch`` 别名展开（layout）共用这张表，
# 避免同一组三元组在两边各写一遍。
ARCH_TRIPLES = {
    "x86_64": ("x86_64", "amd64", "x86_64"),
    "aarch64": ("aarch64", "arm64", "aarch64"),
    "armv7l": ("armv7l", "armhf", "armv7hl"),
    "i686": ("i686", "i386", "i686"),
}

_ARCH_MAP = {
    "Advanced Micro Devices X86-64": ARCH_TRIPLES["x86_64"],
    "AArch64": ARCH_TRIPLES["aarch64"],
    "ARM": ARCH_TRIPLES["armv7l"],
    "Intel 80386": ARCH_TRIPLES["i686"],
}


ELF_MAGIC = b"\x7fELF"


def is_elf(path):
    """判断文件是否以 ELF 魔数开头。

    Args:
        path (str): 待检查的文件路径。

    Returns:
        bool: 是 ELF 返回 True；文件不存在或读不到时返回 False。
    """
    try:
        with open(path, "rb") as stream:
            return stream.read(4) == ELF_MAGIC
    except OSError:
        return False


SHT_DYNAMIC = 6
PT_DYNAMIC = 2
PT_INTERP = 3
PT_LOAD = 1


def has_dynamic_section(path):
    """判断 ELF 是否带动态段（即是否是动态链接的）。

    静态链接的可执行文件没有 ``.dynamic``，``patchelf --set-rpath`` 会直接
    失败并让整个打包中止。这类文件不需要也没有 RPATH，应当跳过。

    这里自己解析文件结构而不是调 ``readelf -d``：后者要依赖外部命令、还要
    解析它随语言环境变化的输出（"There is no dynamic section" 这句话会被
    翻译）。动态段有两种来源，任一命中即算动态链接：

    - 段表里的 ``SHT_DYNAMIC`` 项；
    - 程序头里的 ``PT_DYNAMIC`` 段。部分裁剪过的二进制（例如 ``sstrip``）
      会去掉节表但保留程序头，只看节表会把它们误判成静态链接，进而静默跳过
      依赖收集与 RPATH 重写。

    段表项数遵循 ELF 扩展节索引：``e_shnum == 0`` 时真实节数在 0 号节头的
    ``sh_size`` 里。读取长度按文件实际大小截断，畸形头里巨大的
    ``e_shentsize * e_shnum`` 不会触发一次性超大内存分配。

    Args:
        path (str): ELF 文件路径。

    Returns:
        bool: 有动态段返回 True；不是 ELF 或读不出来返回 False。
    """
    try:
        with open(path, "rb") as stream:
            parsed = _elf_header(stream)
            if parsed is None:
                return False
            header, is_64, order = parsed
            offsets = _program_header_offsets(header, is_64, order)
            if offsets is None:
                return False
            if is_64:
                shoff = int.from_bytes(header[40:48], order)
                shentsize = int.from_bytes(header[58:60], order)
                shnum = int.from_bytes(header[60:62], order)
                sh_size_width = 8
            else:
                shoff = int.from_bytes(header[32:36], order)
                shentsize = int.from_bytes(header[46:48], order)
                shnum = int.from_bytes(header[48:50], order)
                sh_size_width = 4
            phoff, phentsize, phnum = offsets
            if _section_table_has_dynamic(stream, shoff, shentsize, shnum,
                                          order, is_64, sh_size_width):
                return True
            return _program_headers_have_dynamic(stream, phoff, phentsize,
                                                 phnum, order)
    except (OSError, ValueError):
        return False


def _elf_header(stream):
    """读取并校验 ELF 标识与类别/字节序。

    这里只解析两个函数共用的头部前缀；机器类型、段表/程序头字段等差异
    留给调用方，避免把语义不同的解析塞进同一个 helper。

    Args:
        stream: 已打开的二进制文件对象。

    Returns:
        tuple[bytes, bool, str] | None: ``(header, is_64, order)``；不是 ELF
        时返回 None。
    """
    header = stream.read(64)
    if len(header) < 52 or header[:4] != ELF_MAGIC:
        return None
    return header, header[4] == 2, ("big" if header[5] == 2 else "little")


def _program_header_offsets(header, is_64, order):
    """解析程序头表的位置与项大小。

    Args:
        header (bytes): 已读取的 ELF 头。
        is_64 (bool): 是否 ELF64。
        order (str): ``int.from_bytes`` 使用的字节序。

    Returns:
        tuple[int, int, int] | None: ``(phoff, phentsize, phnum)``；64 位头
        不足 64 字节时返回 None。
    """
    if is_64:
        if len(header) < 64:
            return None
        return (int.from_bytes(header[32:40], order),
                int.from_bytes(header[54:56], order),
                int.from_bytes(header[56:58], order))
    return (int.from_bytes(header[28:32], order),
            int.from_bytes(header[42:44], order),
            int.from_bytes(header[44:46], order))


def _elf_file_size(stream):
    """返回已打开文件的字节数。

    Args:
        stream: 已打开的二进制文件对象。

    Returns:
        int: 文件大小；取不到时返回 0。
    """
    try:
        return os.fstat(stream.fileno()).st_size
    except OSError:
        return 0


def _section_table_has_dynamic(stream, shoff, shentsize, shnum, order,
                               is_64, sh_size_width):
    """扫描段表，判断是否存在 ``SHT_DYNAMIC`` 项。

    Args:
        stream: 已打开的二进制文件对象。
        shoff (int): 段表文件偏移。
        shentsize (int): 段表项大小。
        shnum (int): 段表项数量；0 表示扩展节索引。
        order (str): ``"little"`` 或 ``"big"``。
        is_64 (bool): 是否 ELF64。
        sh_size_width (int): 节头 ``sh_size`` 字段宽度（4 或 8）。

    Returns:
        bool: 存在 ``SHT_DYNAMIC`` 时返回 True。
    """
    if not shoff or not shentsize:
        return False
    available = max(0, _elf_file_size(stream) - shoff)
    max_entries = available // shentsize
    if max_entries < 1:
        return False
    if shnum == 0:
        # ELF 扩展节索引：0 号节头的 sh_size 记录真实节数。
        stream.seek(shoff)
        first = stream.read(shentsize)
        size_offset = 32 if is_64 else 20
        if len(first) < size_offset + sh_size_width:
            return False
        shnum = int.from_bytes(
            first[size_offset:size_offset + sh_size_width], order)
    if shnum <= 0:
        return False
    stream.seek(shoff)
    table = stream.read(min(shnum, max_entries) * shentsize)
    for index in range(len(table) // shentsize):
        entry = table[index * shentsize:(index + 1) * shentsize]
        if len(entry) < 8:
            continue
        if int.from_bytes(entry[4:8], order) == SHT_DYNAMIC:
            return True
    return False


def _program_header_types(stream, phoff, phentsize, phnum, order):
    """读取程序头的类型字段列表。

    Args:
        stream: 已打开的二进制文件对象。
        phoff (int): 程序头文件偏移。
        phentsize (int): 程序头项大小。
        phnum (int): 程序头项数量。
        order (str): ``"little"`` 或 ``"big"``。

    Returns:
        list[int]: 程序头类型；布局不可用或没有有效项时返回空列表。
    """
    if not phoff or not phentsize or phnum <= 0:
        return []
    available = max(0, _elf_file_size(stream) - phoff)
    max_entries = available // phentsize
    if max_entries < 1:
        return []
    stream.seek(phoff)
    table = stream.read(min(phnum, max_entries) * phentsize)
    types = []
    for index in range(len(table) // phentsize):
        entry = table[index * phentsize:(index + 1) * phentsize]
        if len(entry) < 4:
            continue
        types.append(int.from_bytes(entry[0:4], order))
    return types


def _program_headers_have_dynamic(stream, phoff, phentsize, phnum, order):
    """扫描程序头，判断是否存在 ``PT_DYNAMIC`` 段。

    Args:
        stream: 已打开的二进制文件对象。
        phoff (int): 程序头文件偏移。
        phentsize (int): 程序头项大小。
        phnum (int): 程序头项数量。
        order (str): ``"little"`` 或 ``"big"``。

    Returns:
        bool: 存在 ``PT_DYNAMIC`` 时返回 True。
    """
    return PT_DYNAMIC in _program_header_types(
        stream, phoff, phentsize, phnum, order)


def is_static_pie(path):
    """判断 ELF 是否是不带动态加载器的静态 PIE。

    静态 PIE（``gcc -static-pie``）是 ``ET_DYN``、没有 ``PT_INTERP``，但有
    非零入口地址和 ``PT_LOAD`` 段。它带 ``PT_DYNAMIC``（用于自重定位），所以
    :func:`has_dynamic_section` 会返回 True，但它不加载动态库、也不使用
    RPATH；``patchelf --set-rpath`` 会改写它的动态段，产物运行时会段错误。
    打包流程据此跳过 RPATH 处理。

    普通共享库同样是 ``ET_DYN`` 且没有 ``PT_INTERP``，但 ``e_entry`` 为 0，
    因此不会被误判成可执行的静态 PIE。

    Args:
        path (str): ELF 文件路径。

    Returns:
        bool: 是静态 PIE 时返回 True；不是 ELF、共享库或读不出来时返回 False。
    """
    try:
        with open(path, "rb") as stream:
            parsed = _elf_header(stream)
            if parsed is None:
                return False
            header, is_64, order = parsed
            if int.from_bytes(header[16:18], order) != 3:     # 仅 ET_DYN
                return False
            if is_64:
                entry = int.from_bytes(header[24:32], order)
            else:
                entry = int.from_bytes(header[24:28], order)
            if not entry:
                return False
            offsets = _program_header_offsets(header, is_64, order)
            if offsets is None:
                return False
            types = _program_header_types(stream, *offsets, order)
            return PT_INTERP not in types and PT_LOAD in types
    except (OSError, ValueError):
        return False


def read_needed(path, readelf="readelf", *, commands):
    """读取 ELF 对象的 DT_NEEDED soname 列表。

    Args:
        path (str): ELF 文件路径。
        readelf (str): readelf 命令路径。
        commands (CommandPort): 执行 readelf 的命令端口。

    Returns:
        list[str]: DT_NEEDED 中出现的 soname 列表。
    """
    _, output = commands.run([readelf, "-d", path],
                             env={"LC_ALL": "C", "LANG": "C"}, check=False)
    needed = []
    for line in output.splitlines():
        if "(NEEDED)" not in line:
            continue
        left = line.find("[")
        right = line.find("]", left + 1)
        if left >= 0 and right > left:
            needed.append(line[left + 1:right])
    return needed


def _strip_ldd_address(text):
    """去掉 ldd 输出行尾的 `` (0x...)`` 装载地址。

    ``ldd`` 的格式是 ``name => path (0x地址)``；路径本身可能包含空格和
    括号（如 ``/tmp/a (b)/libx.so``），按第一个 ``" ("`` 切分会截断路径，
    因此按行尾的 ``" (0x"`` 反向定位。

    Args:
        text (str): ``=>`` 右侧或绝对路径行。

    Returns:
        str: 去掉地址后缀的路径/状态文本。
    """
    text = text.strip()
    marker = text.rfind(" (0x")
    if marker >= 0 and text.endswith(")"):
        return text[:marker].strip()
    return text


def ldd_map(path, env=None, *, commands):
    """用 ldd 建立 soname 到实际路径的映射。

    这里不把 ldd 的 "not found" 直接当成致命错误：系统过滤名单内的库
    （``libnsl``/``libcrypt`` 等）在最小构建机上可能缺失，而它们本来就不会
    被收集；是否致命取决于该依赖是否需要随包分发，由调用方决定。

    Args:
        path (str): ELF 文件路径。
        env (dict): 传给子进程的环境变量覆盖。
        commands (CommandPort): 执行 ldd 的命令端口。

    Returns:
        tuple[dict[str, str], set[str]]: ``(soname → 实际路径映射,
        ldd 报告 not found 的 soname 集合)``；非动态可执行文件返回空映射与
        空集合。
    """
    _, output = commands.run(["ldd", path], env=env, check=False)
    if "not a dynamic executable" in output:
        return {}, set()
    result = {}
    missing = set()
    for line in output.splitlines():
        line = line.strip()
        if "=>" in line:
            left, right = line.split("=>", 1)
            name = left.strip()
            resolved = _strip_ldd_address(right)
            if resolved.split(None, 2)[:2] == ["not", "found"]:
                # ldd 用 "=> not found" 表示依赖无法解析（允许制表符/多空格）。
                missing.add(name)
                continue
            if resolved and resolved != "not":
                result[name] = resolved
        elif line.startswith("/"):
            resolved = _strip_ldd_address(line)
            if resolved != line:
                result[os.path.basename(resolved)] = resolved
    return result, missing


def machine_arch(path, readelf="readelf", *, commands):
    """读取 ELF 架构并转换为各包格式使用的架构名。

    Args:
        path (str): ELF 文件路径。
        readelf (str): readelf 命令路径。
        commands (CommandPort): 执行 readelf 的命令端口。

    Returns:
        tuple[str, str, str]: 依次为 tar、deb、rpm 架构名。
    """
    _, output = commands.run([readelf, "-h", path],
                             env={"LC_ALL": "C", "LANG": "C"}, check=False)
    machine = ""
    for line in output.splitlines():
        if "Machine:" in line:
            machine = line.split("Machine:", 1)[1].strip()
            break
    return _ARCH_MAP.get(machine, ("unknown", "unknown", "unknown"))


def is_elf_executable(path):
    """判断 ELF 是否是可直接执行的程序，而不是共享库。

    可执行文件有三种合法形态：``ET_EXEC``；带 ``PT_INTERP`` 的 ``ET_DYN``
    （PIE）；以及 ``gcc -static-pie`` 产出的静态 PIE——``ET_DYN``、没有
    ``PT_INTERP``，但有非零入口地址和 ``PT_LOAD`` 段。普通共享库是
    ``ET_DYN``、没有解释器且 ``e_entry`` 通常为 0，不能作为包的主程序。
    POSIX 上还要求宿主可执行位，避免把随便一个 ELF 数据文件当程序、打出
    解压后无法启动的包；Windows 没有 POSIX 权限语义，只看 ELF 结构。

    Args:
        path (str): ELF 文件路径。

    Returns:
        bool: 是 ELF 且（POSIX 上）带可执行位时返回 True；共享库、非 ELF、
        读不到或没有可执行位时返回 False。
    """
    if not host.is_windows() and not os.access(path, os.X_OK):
        return False
    try:
        with open(path, "rb") as stream:
            parsed = _elf_header(stream)
            if parsed is None:
                return False
            header, is_64, order = parsed
            e_type = int.from_bytes(header[16:18], order)
            if e_type == 2:                     # ET_EXEC
                return True
            if e_type != 3:                     # ET_DYN（PIE/静态 PIE/共享库）
                return False
            if is_64:
                e_entry = int.from_bytes(header[24:32], order)
            else:
                e_entry = int.from_bytes(header[24:28], order)
            offsets = _program_header_offsets(header, is_64, order)
            if offsets is None:
                return False
            phoff, phentsize, phnum = offsets
            if not phoff or not phentsize or phnum <= 0:
                return False
            available = max(0, os.fstat(stream.fileno()).st_size - phoff)
            stream.seek(phoff)
            table = stream.read(min(phnum, available // phentsize) * phentsize)
            has_load = False
            for index in range(len(table) // phentsize):
                entry = table[index * phentsize:(index + 1) * phentsize]
                if len(entry) < 4:
                    continue
                program_type = int.from_bytes(entry[0:4], order)
                if program_type == 3:
                    return True                    # PT_INTERP
                if program_type == 1:
                    has_load = True                # PT_LOAD
            # 静态 PIE：没有解释器，但仍有入口地址与可加载段。纯共享库的
            # e_entry 通常为 0，据此区分两者。
            return bool(e_entry) and has_load
    except (OSError, ValueError):
        return False
