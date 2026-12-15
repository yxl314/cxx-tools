# -*- coding: utf-8 -*-
"""各包格式共用的构建块：归档条目权限位、归档写入与 .run 的 payload。"""

import contextlib
import os
import stat
import tarfile
import tempfile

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


# Windows 重解析标签：directory junction（挂载点）。Python 3.11 的 ``stat``
# 模块既没有 ``IO_REPARSE_TAG_MOUNT_POINT`` 常量，也没有 ``os.path.isjunction``，
# 只能按 Windows SDK 里的取值兜底（0xA0000003）。
_IO_REPARSE_TAG_MOUNT_POINT = getattr(
    stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def is_junction(path):
    """判断路径是否是 Windows directory junction（重解析点）。

    Windows 上 ``mklink /J`` 创建的 junction 在 ``os.path.islink`` 看来不是
    符号链接（``os.path.isdir`` 为 True），但语义上同样是「目录链接」：归档
    写入不能无条件递归进去，否则会把目标目录内容重复打包、越出 staging 根，
    成环时（junction 指回祖先目录）直接无限递归。Python 3.12+ 有
    ``os.path.isjunction``；更老的解释器按 ``lstat`` 的重解析属性兜底（Python
    3.11 的 ``stat`` 模块没有对应的标签常量，用 Windows SDK 的 0xA0000003）。

    Args:
        path (str): 待判定路径。

    Returns:
        bool: Windows 上是 junction 返回 True；其它平台恒为 False。
    """
    if not host.is_windows():
        return False
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            return bool(isjunction(path))
        except (OSError, ValueError):
            return False
    try:
        info = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    reparse_tag = getattr(info, "st_reparse_tag", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(attributes & reparse) and reparse_tag == _IO_REPARSE_TAG_MOUNT_POINT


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


@contextlib.contextmanager
def atomic_output(ctx, fmt, *, suffix=".tmp"):
    """让 writer 先写临时文件，成功后原子替换最终产物。

    多数写包工具（``tarfile.open(..., "w:gz")``、``zipfile.ZipFile(..., "w")``、
    ``dpkg-deb --build`` 等）在打开输出路径时就会截断同名旧文件：如果本次
    运行随后失败，上一次成功产物已经被毁掉（或变成半成品）。这里让 writer
    写同目录下的临时文件，成功返回后 ``os.replace`` 原子替换（同一文件系统
    内 rename，目标路径永远要么是旧文件、要么是完整新文件）；失败时删临时
    文件，旧产物与 out_dir 都不会被改动。

    临时文件放在 ``out_dir`` 而不是 ``work_dir``：``os.replace`` 只有同一
    文件系统内才是原子的，而 out_dir 可能位于另一个挂载点。

    Args:
        ctx (PackageContext): 打包上下文。
        fmt (str): 格式名，例如 ``tar.gz``、``deb``。
        suffix (str): 临时文件名后缀。默认 ``.tmp``；写包工具按扩展名决定
            实际输出名时必须显式指定（``hdiutil`` 会给自己追加 ``.dmg``，
            临时名不以 ``.dmg`` 结尾时 writer 实际写出的路径就与
            ``os.replace`` 的源路径不一致）。

    Yields:
        str: 供 writer 写入的临时文件路径（文件尚未创建）。

    Raises:
        OSError: 临时文件无法创建或最终替换失败。
    """
    final = output_path(ctx, fmt)
    directory = os.path.dirname(final) or "."
    handle, temporary = tempfile.mkstemp(
        prefix="." + os.path.basename(final) + ".", suffix=suffix,
        dir=directory)
    os.close(handle)
    # mkstemp 会先创建空文件；写包工具（tarfile/zipfile/dpkg-deb）需要自己
    # 创建输出文件，先删掉占位文件。
    os.remove(temporary)
    try:
        yield temporary
    except BaseException:
        _remove_if_exists(temporary)
        raise
    try:
        os.replace(temporary, final)
    except BaseException:
        _remove_if_exists(temporary)
        raise


def _remove_if_exists(path):
    """删除文件；不存在或删不掉时忽略。

    Args:
        path (str): 待删除路径。
    """
    try:
        os.remove(path)
    except OSError:
        pass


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


def archive_directory_mode(path):
    """返回目录条目应记录的权限位。

    与 :func:`archive_entry_mode` 同一套口径：POSIX 上取源目录真实权限，
    Windows 上没有 POSIX 权限位，固定 0755（与 tar 目录条目一致）。

    Args:
        path (str): 源目录路径。

    Returns:
        int: 目录权限位。
    """
    if host.is_windows():
        return _WINDOWS_MODE_EXECUTABLE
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


def _owner_filter(tarinfo):
    """把 tar 条目的属主/属组归一为 root:root。

    tar 归档默认记录构建用户的 uid/gid。``.run`` 是安装器：以 root 运行时
    解包器会按归档恢复属主，目标文件会归到构建机用户（例如 1000:1000），
    而不是系统安装应有的 0:0，也可能在目标机上误归给同 uid 的无关用户。
    payload 在生成时就写成 ``root:root``，比依赖解包器的
    ``--no-same-owner``/``--owner`` 参数更可移植（POSIX tar 实现对这些
    GNU 扩展参数支持不一致），也保证 payload 本身与构建用户无关、可复现。

    Args:
        tarinfo (tarfile.TarInfo): tarfile 正在加入的条目。

    Returns:
        tarfile.TarInfo: 属主/属组已归一为 0:0 的条目。
    """
    tarinfo.uid = 0
    tarinfo.gid = 0
    tarinfo.uname = "root"
    tarinfo.gname = "root"
    return tarinfo


def _payload_filter(tarinfo):
    """``.run`` payload 的条目过滤器：权限规则 + 属主归一。

    Args:
        tarinfo (tarfile.TarInfo): tarfile 正在加入的条目。

    Returns:
        tarfile.TarInfo: 处理后的条目。
    """
    return _owner_filter(_archive_filter(tarinfo))


def _add_tree(archive, path, arcname, archive_filter):
    """把一条路径写入 tar 归档，并自行递归普通目录（不穿越 junction）。

    标准库 ``tarfile.add`` 把 Windows directory junction 当普通目录递归进去：
    目标内容被重复打包、越出 staging 根，junction 指回祖先目录时还会无限
    递归。这里用 ``recursive=False`` 只写当前条目、递归由本函数控制：
    junction 与目录符号链接一样只保留自身条目、不进入目标。POSIX 行为与
    ``tarfile.add`` 一致（先写条目，再按名字排序递归子项）。

    Args:
        archive (tarfile.TarFile): 目标 tar 归档对象。
        path (str): 磁盘上的源路径。
        arcname (str): 归档内路径（以 ``/`` 分隔）。
        archive_filter (callable): 条目过滤器（权限位/属主归一）。
    """
    archive.add(path, arcname=arcname, recursive=False,
                filter=archive_filter)
    if not (os.path.isdir(path) and not os.path.islink(path)
            and not is_junction(path)):
        return
    for name in sorted(os.listdir(path)):
        _add_tree(archive, os.path.join(path, name),
                  arcname + "/" + name, archive_filter)


def add_stage(ctx, archive, prefix="", *, normalize_owner=False):
    """把 staging 根目录内容加入 tar 归档。

    ``tar.gz``、rpm 的 Source 归档与 ``.run`` 的安装 payload 共用这一份写入：
    三种 tar 必须给出同一套条目集合，目录链接（符号链接与 Windows junction）
    只保留自身条目、不递归进目标。

    Args:
        ctx (PackageContext): 打包上下文。
        archive (tarfile.TarFile): 目标 tar 归档对象。
        prefix (str): 归档内的路径前缀，例如 ``myapp-1.0.0/``；空表示根目录。
        normalize_owner (bool): True 时把条目属主/属组归一为 ``root:root``
            （``.run`` 的安装 payload 用）；普通 tar.gz 归档保真记录源属主。
    """
    archive_filter = _payload_filter if normalize_owner else _archive_filter
    for name in sorted(os.listdir(ctx.stage_root)):
        _add_tree(archive, os.path.join(ctx.stage_root, name),
                  prefix + name, archive_filter)


def payload_tar(ctx):
    """生成 .run 使用的内部 payload 压缩包。

    属主/属组归一为 ``root:root``：``.run`` 作为系统安装器，安装出的文件
    必须是 0:0（与 deb/rpm 的 root:root 一致），不能带上构建用户。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: payload 压缩包路径。
    """
    payload = os.path.join(ctx.work_dir, "payload.tar.gz")
    with tarfile.open(payload, "w:gz") as archive:
        add_stage(ctx, archive, normalize_owner=True)
    return payload
