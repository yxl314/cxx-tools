# -*- coding: utf-8 -*-
"""打包结果报告：staging manifest、GLIBC 审计与 SHA256SUMS。

这些是"已经产出了什么"的只读描述或附属产物，不参与构建/暂存流程本身；
放在这里使 :class:`cxx_tools.pkg.core.Packager` 只保留编排与生命周期。

本模块内部使用，不属于公开 API。
"""

import hashlib
import os
import re
import shutil
import tempfile

from .deps.elf import has_dynamic_section, is_elf
from .errors import PackError
from .formats.common import archive_entry_mode
from .layout import install_path, readelf_command
from ..common import host
from ..common.log import emit, log, warn

# 人类可读大小的换算基数。它是约定量，不是实现细节。
BYTES_PER_UNIT = 1024

# 流式读取校验和的块大小。
CHUNK_SIZE = 1024 * 1024

# SHA256SUMS 的规范行格式：``<64 位小写 hex><两个空格><文件名>``（与
# ``sha256sum`` 的输出一致）。只用来判断"这份清单是不是本工具写的"。
_CHECKSUM_LINE_RE = re.compile(r"^([0-9a-f]{64})  (.+)$")


def human_size(size):
    """把字节数转换为便于阅读的大小。

    Args:
        size (int): 字节数。

    Returns:
        str: 形如 ``1.5M`` 的可读字符串。
    """
    value = float(size)
    for unit in ("B", "K", "M"):
        if value < BYTES_PER_UNIT:
            if unit == "B":
                return "%d%s" % (int(value), unit)
            return "%.1f%s" % (value, unit)
        value /= BYTES_PER_UNIT
    return "%.1fG" % value


def print_manifest(stage_root):
    """打印 staging 中的文件、类型、大小和权限。

    Args:
        stage_root (str): staging 根目录。
    """
    emit("path                                      type    size    mode\n")
    for base, dirs, files in os.walk(stage_root):
        dirs.sort()
        for name in sorted(dirs + files):
            path = os.path.join(base, name)
            display = install_path(stage_root, path)
            info = os.lstat(path)
            mode = "%04o" % (info.st_mode & 0o7777)
            if os.path.islink(path):
                emit("%-41s %-7s %-7s %s -> %s\n" % (
                    display, "symlink", "-", mode, os.readlink(path)))
            elif os.path.isdir(path):
                emit("%-41s %-7s %-7s %s\n" % (
                    display, "dir", "-", mode))
            else:
                # 与 zip/tar 写入共用同一套权限规则：Windows 上显示固定
                # 0755/0644，而不是无意义的 stat 只读属性。
                mode = "%04o" % archive_entry_mode(path, name)
                emit("%-41s %-7s %-7s %s\n" % (
                    display, "file", human_size(info.st_size), mode))


def glibc_requirement(stage_root, readelf, *, commands):
    """扫描 staging 中的 ELF，返回最高 GLIBC 版本需求和参与统计的文件数。

    Args:
        stage_root (str): staging 根目录。
        readelf (str): readelf 命令。
        commands (CommandPort): 执行 readelf 的命令端口。

    Returns:
        tuple[tuple[int, int] or None, int]: 最高 ``(主版本, 次版本)`` 需求；
            没有任何 GLIBC 需求时为 None；第二项为包含 GLIBC 需求的 ELF
            文件数。

    Raises:
        PackError: 有动态 ELF 但 readelf 不可用，或 readelf 执行失败；
            此时不能把"无法审计"伪装成"没有 GLIBC 需求"。
    """
    found = []
    # 静态链接的 ELF 没有动态段，也就不可能有 GLIBC 版本需求：先按纯 Python
    # 解析筛掉，静态产物因此不依赖 readelf。
    dynamic = []
    for base, dirs, files in os.walk(stage_root):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(base, name)
            if (os.path.isfile(path) and is_elf(path) and
                    has_dynamic_section(path)):
                dynamic.append(path)
    if not dynamic:
        return None, 0
    if not shutil.which(readelf):
        raise PackError(
            "readelf not found: %s; cannot audit GLIBC requirements for "
            "%d dynamic ELF file(s)" % (readelf, len(dynamic)))
    failed = []
    for path in dynamic:
        # 与 readelf -h/-d 的解析一致：用 C locale 固定输出，不受宿主语言
        # 环境影响（readelf 的提示文本会被 gettext 翻译）。
        returncode, output = commands.run(
            [readelf, "--version-info", path],
            env={"LC_ALL": "C", "LANG": "C"}, check=False)
        if returncode != 0:
            failed.append((path, returncode))
            continue
        for match in re.finditer(r"GLIBC_(\d+)\.(\d+)", output):
            found.append(
                (int(match.group(1)), int(match.group(2)), path))
    if failed:
        path, returncode = failed[0]
        raise PackError(
            "readelf --version-info failed (exit %s) for %s; cannot audit "
            "GLIBC requirements" % (returncode, path))
    if not found:
        return None, 0
    required = max((item[0], item[1]) for item in found)
    return required, len(set(item[2] for item in found))


def check_glibc(config, stage_root, enforce=True, *, commands):
    """报告 GLIBC 需求，并在超过 ``[package] max_glibc`` 时阻止写包。

    Args:
        config (Config): 项目配置。
        stage_root (str): staging 根目录。
        enforce (bool): 为 True 时超限即失败；否则只报告。
        commands (CommandPort): 执行 readelf 的命令端口。

    Raises:
        PackError: 需求超过 ``[package] max_glibc``，或设置了 max_glibc
            但无法完成审计。
    """
    limit_text = config.get("package", "max_glibc")
    try:
        required, count = glibc_requirement(
            stage_root, readelf_command(config), commands=commands)
    except PackError as exc:
        # max_glibc 是硬约束：不能审计时不能放行。没有设置上限时只警告，
        # 因为这里只是附加报告，不改变包能否使用。
        if enforce and limit_text:
            raise
        warn("glibc: audit unavailable: %s" % exc)
        return
    if required is None:
        log("glibc: no GLIBC version requirement (%d file(s)), limit %s" % (
            count, limit_text or "none"))
        return
    text = "%d.%d" % required
    log("glibc: required max %s (%d files), limit %s" % (
        text, count, limit_text or "none"))
    if enforce and limit_text:
        limit = tuple(int(item) for item in limit_text.split(".", 1))
        if required > limit:
            raise PackError(
                "glibc requirement %s exceeds [package] max_glibc %s" % (
                    text, limit_text))


def _default_file_mode():
    """返回按当前 umask 的普通文件权限位。

    除 SHA256SUMS 外的包产物都由普通写入创建，权限是 ``0o666 & ~umask``
    （通常是 0644/0664）。``tempfile.mkstemp`` 固定创建 0600 的临时文件，
    写校验和时要显式改成同一权限，否则多用户构建机/发布流程里别的账号读
    不了 SHA256SUMS，而旁边的包可以读。

    Returns:
        int: ``0o666 & ~umask``。
    """
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def _remove_stale_checksums(out_dir, name):
    """删除上一次运行留下、且确认由本工具生成的 SHA256SUMS。

    只在 ``[package].checksums = false`` 时调用：本次运行不写校验和，若不清
    理，上一次的清单会继续指向旧包甚至已删除的包，自动化脚本会把它当成当前
    产物（``sha256sum -c`` 报文件不存在，或校验的是上一版包）。

    保守判定——只有"看起来就是本工具"的清单才删：每行必须是
    ``<64 位小写 hex><两个空格><裸文件名>``、文件非空、文件名不含路径分隔符
    （天然落在 ``out_dir`` 内），且全部以本次 ``[project].name`` 的包名前缀
    （``name-``/``name_``）开头。任何一条不满足都当作手工维护的文件原样
    保留，绝不误删。

    Args:
        out_dir (str): 输出目录。
        name (str): 本次运行的项目名（包名前缀）。

    Returns:
        str or None: 实际删除的路径；没有删除时返回 None。
    """
    path = os.path.join(out_dir, "SHA256SUMS")
    if not os.path.isfile(path):
        return None
    try:
        # newline="" 保留原始行尾：本工具只写 LF，出现 CR 就不是本工具的产物。
        with open(path, "r", encoding="utf-8", newline="") as stream:
            lines = [line.rstrip("\n") for line in stream]
    except (OSError, UnicodeDecodeError):
        return None
    entries = [line for line in lines if line]
    if not entries:
        # 本工具不会写出空清单：内容异常，按用户文件保留。
        return None
    prefixes = (name + "-", name + "_")
    for line in entries:
        if "\r" in line:
            return None
        match = _CHECKSUM_LINE_RE.match(line)
        if match is None:
            return None
        filename = match.group(2)
        if (filename in (".", "..")
                or os.path.basename(filename) != filename
                or "\\" in filename):
            return None
        if not filename.startswith(prefixes):
            return None
    try:
        os.remove(path)
    except OSError as exc:
        warn("cannot remove stale checksums %s: %s" % (path, exc))
        return None
    log("checksums: removed stale %s ([package].checksums = false)" % path)
    return path


def write_checksums(config, out_dir, created):
    """为本次生成的包写入 SHA256SUMS（关闭校验和时清理陈旧清单）。

    Args:
        config (Config): 项目配置。
        out_dir (str): 输出目录。
        created (list[str]): 已生成的包文件路径。

    Returns:
        str or None: 校验和文件路径；关闭校验和或没有产物时返回 None。
    """
    if not config.get_bool("package", "checksums"):
        _remove_stale_checksums(out_dir, config.name)
        return None
    if not created:
        return None
    path = os.path.join(out_dir, "SHA256SUMS")
    lines = []
    for item in created:
        digest = hashlib.sha256()
        with open(item, "rb") as stream:
            while True:
                chunk = stream.read(CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
        lines.append("%s  %s\n" % (
            digest.hexdigest(), os.path.basename(item)))
    # 显式 LF：校验和文件是跨平台比较的文本产物，Windows 构建机输出的
    # CRLF 会让 `sha256sum -c` 把 \r 当成文件名的一部分而校验失败。
    # 先写临时文件再原子替换：写校验和失败时不能把上一次的 SHA256SUMS
    # 截断，否则失败运行会毁掉上一次成功运行的验证数据。
    handle, temporary = tempfile.mkstemp(
        prefix=".SHA256SUMS.", suffix=".tmp", dir=out_dir)
    os.close(handle)
    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
            stream.writelines(lines)
        # mkstemp 的 0600 是临时文件的权限，不是发布产物的权限：与其它
        # 包产物对齐到 umask 默认值。Windows 没有 POSIX 权限位，跳过。
        if not host.is_windows():
            os.chmod(temporary, _default_file_mode())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise
    log("checksums: %s" % path)
    return path
