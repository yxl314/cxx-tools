# -*- coding: utf-8 -*-
"""zip：把 staging 打成 zip（Windows 产物，也适用于其他平台）。

条目按路径排序、时间戳固定，便于产物可复现；文件权限写进
``external_attr``，在 Unix 上解压时保留可执行位。使用标准库 ``zipfile``。

目录同样写条目：空目录在 zip 里没有隐式表示（不像 tar 可以先写子文件再让
解包器补目录），不显式写入就会从包里消失。目录条目的 zip 内路径以 ``/``
结尾，``external_attr`` 高 16 位写 ``S_IFDIR | mode``、低 16 位写 DOS 目录
标志，与 ``zipfile.ZipFile.mkdir`` 的约定一致。

文件内容流式写入（``ZipFile.open(info, "w")`` + ``shutil.copyfileobj``）：
``writestr`` 需要完整的 ``bytes``，大文件会把整个文件读进内存，峰值 RSS
随 staging 里最大文件增长。
"""

import os
import shutil
import stat
import zipfile

from ...common.log import log
from .common import (archive_directory_mode, archive_entry_mode,
                     atomic_output, is_junction, output_path)

# 固定时间戳（zip 能表示的最早时间），保证同样输入产生同样字节。
_FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)

# zip 里写「Unix」创建系统，解压工具才会按 external_attr 恢复权限。
_CREATE_SYSTEM_UNIX = 3

def _stage_entries(stage_root):
    """列出 staging 里的条目（含符号链接）并生成 zip 内路径。

    不直接用 ``os.walk``：目录符号链接会被归到 ``dirs``（默认不下钻），
    文件和目录链接都不会出现在 ``files`` 里，于是 zip 静默丢条目；断链
    出现在 ``files`` 里时 ``open()`` 跟随目标又会抛 FileNotFoundError。
    ZIP 与 tar 一样支持符号链接条目（``external_attr`` 高 16 位写
    ``S_IFLNK``，内容为链接目标），因此这里显式保留链接，语义与 tar 一致。

    Windows 的 directory junction（``mklink /J``）在 ``os.path.islink`` 看来
    不是链接，但同样是「目录链接」：只写目录条目、不递归，否则目标内容会被
    重复打包、越出 staging 根，junction 指回祖先目录时还会无限递归。

    Args:
        stage_root (str): staging 根目录。

    Returns:
        list[tuple[str, str, str or None]]: ``(源路径, zip 内相对路径,
        符号链接目标)``；普通文件的第三项为 None。目录条目的路径以 ``/``
        结尾、第三项为 None（与普通文件靠结尾 ``/`` 区分）。按 zip 内路径
        排序。
    """
    entries = []

    def visit(directory, relative):
        """递归收集一个目录下的条目。

        Args:
            directory (str): 磁盘上的目录路径。
            relative (str): 该目录对应 zip 内相对路径前缀（以 / 分隔）。
        """
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            arcname = relative + name
            if os.path.islink(path):
                entries.append((path, arcname, os.readlink(path)))
            elif is_junction(path):
                # junction 与目录符号链接同一语义：保留目录条目，不进入
                # 目标（junction 没有可移植的 readlink 目标，也不应打包目标
                # 内容）。
                entries.append((path, arcname + "/", None))
            elif os.path.isdir(path):
                # 目录自身也要写条目：空目录只能靠它保留，非空目录的权限位
                # 也靠它记录（解包器会按条目创建目录）。
                entries.append((path, arcname + "/", None))
                visit(path, arcname + "/")
            else:
                entries.append((path, arcname, None))

    visit(stage_root, "")
    entries.sort(key=lambda item: item[1])
    return entries


def _symlink_info(arcname):
    """构造符号链接条目的 zip 元信息。

    Args:
        arcname (str): zip 内相对路径。

    Returns:
        zipfile.ZipInfo: 权限位为 ``S_IFLNK | 0o777`` 的条目信息。
    """
    info = _zip_info(arcname, 0o777)
    info.external_attr = ((stat.S_IFLNK | 0o777) << 16) | 0
    return info


def _directory_info(arcname, mode):
    """构造目录条目的 zip 元信息。

    目录条目不压缩（内容为空），``external_attr`` 高 16 位写
    ``S_IFDIR | mode``，低 16 位写 DOS 目录属性，解包器才会按目录恢复。

    Args:
        arcname (str): 以 ``/`` 结尾的 zip 内相对路径。
        mode (int): 目录权限位。

    Returns:
        zipfile.ZipInfo: 权限位为 ``S_IFDIR | mode`` 的目录条目信息。
    """
    info = _zip_info(arcname, mode)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = ((stat.S_IFDIR | mode) << 16) | 0x10
    return info


def _zip_info(arcname, mode):
    """构造固定时间戳的 zip 条目信息。

    ``external_attr`` 高 16 位写 ``S_IFREG | mode``：只写权限位时 Info-ZIP
    的 ``zipinfo`` 把类型列显示成 ``?``（"未知文件类型"），部分第三方工具
    也按未知类型处理。目录/符号链接条目分别写 ``S_IFDIR``/``S_IFLNK``，三者
    保持一致。

    Args:
        arcname (str): zip 内相对路径。
        mode (int): 源文件的权限位。

    Returns:
        zipfile.ZipInfo: 已配置压缩方式与权限的条目。
    """
    info = zipfile.ZipInfo(arcname, date_time=_FIXED_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = _CREATE_SYSTEM_UNIX
    info.external_attr = ((stat.S_IFREG | (mode & 0o777)) << 16)
    return info


def write_zip(ctx):
    """生成 zip 包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的包路径。
    """
    output = output_path(ctx, "zip")
    with atomic_output(ctx, "zip") as temporary:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for path, arcname, link_target in _stage_entries(ctx.stage_root):
                if link_target is not None:
                    archive.writestr(_symlink_info(arcname),
                                     os.fsencode(link_target))
                    continue
                if arcname.endswith("/"):
                    archive.writestr(
                        _directory_info(arcname,
                                        archive_directory_mode(path)), b"")
                    continue
                info = _zip_info(arcname, archive_entry_mode(path, arcname))
                # 流式写入：内存占用是固定大小的缓冲区，不随文件大小增长。
                with open(path, "rb") as source, \
                        archive.open(info, "w") as target:
                    shutil.copyfileobj(source, target)
    log("created %s" % output)
    return output
