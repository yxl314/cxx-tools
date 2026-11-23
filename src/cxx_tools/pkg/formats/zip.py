# -*- coding: utf-8 -*-
"""zip：把 staging 打成 zip（Windows 产物，也适用于其他平台）。

条目按路径排序、时间戳固定，便于产物可复现；文件权限写进
``external_attr``，在 Unix 上解压时保留可执行位。使用标准库 ``zipfile``。
"""

import os
import stat
import zipfile

from ..layout import package_name
from ..support.command import log
from .common import archive_entry_mode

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

    Args:
        stage_root (str): staging 根目录。

    Returns:
        list[tuple[str, str, str or None]]: ``(源路径, zip 内相对路径,
        符号链接目标)``；普通文件的第三项为 None。按 zip 内路径排序。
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
            elif os.path.isdir(path):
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


def _zip_info(arcname, mode):
    """构造固定时间戳的 zip 条目信息。

    Args:
        arcname (str): zip 内相对路径。
        mode (int): 源文件的权限位。

    Returns:
        zipfile.ZipInfo: 已配置压缩方式与权限的条目。
    """
    info = zipfile.ZipInfo(arcname, date_time=_FIXED_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = _CREATE_SYSTEM_UNIX
    info.external_attr = (mode & 0o777) << 16
    return info


def write_zip(ctx):
    """生成 zip 包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的包路径。
    """
    output = os.path.join(
        ctx.out_dir, package_name("zip", ctx.name, ctx.version, ctx.arch))
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, arcname, link_target in _stage_entries(ctx.stage_root):
            if link_target is not None:
                archive.writestr(_symlink_info(arcname),
                                 os.fsencode(link_target))
                continue
            mode = archive_entry_mode(path, arcname)
            with open(path, "rb") as stream:
                archive.writestr(_zip_info(arcname, mode), stream.read())
    log("created %s" % output)
    return output
