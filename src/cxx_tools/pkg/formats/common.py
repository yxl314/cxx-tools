# -*- coding: utf-8 -*-
"""各包格式共用的构建块：归档条目权限位、归档写入与 .run 的 payload。"""

import os
import stat
import tarfile

from ...common import host
from ...common.errors import ConfigError
from ..layout import package_name


# Windows 没有 POSIX 权限位，os.stat().st_mode 只反映只读属性（同一份文件
# 可能是 0666 或 0777），写进归档既无意义又破坏可复现性。Windows 产物统一
# 按扩展名写固定权限位：解压到 POSIX 时入口仍可执行，其余文件不可执行。
_WINDOWS_EXECUTABLE_SUFFIXES = (".exe", ".bat", ".cmd", ".com")
_WINDOWS_MODE_EXECUTABLE = 0o755
_WINDOWS_MODE_REGULAR = 0o644


def reject_multiline(value, label, detail):
    """拒绝会把单行包元数据字段变成多行的值。

    deb 的 Deb822 control 与 rpm 的 spec 都是"一行一个字段"：值里出现换行
    会让后续内容变成新字段（元数据被注入或打包工具报语法错误）。两种格式
    各写一遍时，很容易只在一处漏掉某个空白字符。

    Args:
        value (str): 字段值。
        label (str): 配置项名，例如 ``[package].maintainer``。
        detail (str): 所属格式的单行字段说明。

    Raises:
        ConfigError: 值含 CR、LF 或 NUL。
    """
    if any(char in str(value) for char in ("\n", "\r", "\0")):
        raise ConfigError(
            "{0} must be a single line ({1})".format(label, detail))


def output_path(ctx, fmt):
    """返回某个包格式的输出路径。

    格式名决定扩展名/前缀，文件名规则由 :func:`..layout.package_name` 统一
    决定；包路径只在这里拼一次。

    Args:
        ctx (PackageContext): 打包上下文。
        fmt (str): 格式名，例如 ``tar.gz``、``run``。

    Returns:
        str: 输出文件的绝对路径。
    """
    filename = package_name(fmt, ctx.name, ctx.version, ctx.arch)
    return os.path.join(ctx.out_dir, filename)


def archive_entry_mode(path, arcname):
    """返回归档条目应记录的权限位。

    zip 写入、tar 写入与 ``--list`` manifest 共用这一份规则，避免包内权限与
    显示出来的权限不一致。

    Args:
        path (str): 源文件路径。
        arcname (str): 归档内相对路径（只用来判断扩展名）。

    Returns:
        int: 权限位。POSIX 上取源文件真实权限；Windows 上按扩展名给固定值。
    """
    if host.is_windows():
        if arcname.lower().endswith(_WINDOWS_EXECUTABLE_SUFFIXES):
            return _WINDOWS_MODE_EXECUTABLE
        return _WINDOWS_MODE_REGULAR
    return stat.S_IMODE(os.stat(path).st_mode)


def _archive_filter(tarinfo):
    """tar 条目的权限过滤器：Windows 上固定权限位，POSIX 原样透传。

    与 zip 的 :func:`archive_entry_mode` 对齐：Windows 上 tar.gz 同样不写
    无意义的 stat 模式，保证同一套 staging 在两种格式里权限一致、可复现。

    Args:
        tarinfo (tarfile.TarInfo): tarfile 正在加入的条目。

    Returns:
        tarfile.TarInfo: 处理后的条目。
    """
    if not host.is_windows():
        return tarinfo
    if tarinfo.isdir():
        tarinfo.mode = 0o755
    elif tarinfo.isfile():
        tarinfo.mode = archive_entry_mode(
            tarinfo.name, os.path.basename(tarinfo.name))
    return tarinfo


def add_stage(ctx, archive, prefix=""):
    """把 staging 根目录内容加入 tar 归档。

    Args:
        ctx (PackageContext): 打包上下文。
        archive (tarfile.TarFile): 目标 tar 归档对象。
        prefix (str): 归档内的路径前缀，例如 ``myapp-1.0.0/``；空表示根目录。
    """
    for name in sorted(os.listdir(ctx.stage_root)):
        archive.add(os.path.join(ctx.stage_root, name),
                    arcname=prefix + name, filter=_archive_filter)


def payload_tar(ctx):
    """生成 .run 使用的内部 payload 压缩包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: payload 压缩包路径。
    """
    payload = os.path.join(ctx.work_dir, "payload.tar.gz")
    with tarfile.open(payload, "w:gz") as archive:
        add_stage(ctx, archive)
    return payload
