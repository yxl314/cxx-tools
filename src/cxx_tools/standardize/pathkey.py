# -*- coding: utf-8 -*-
"""文件身份去重键：识别"同一文件的不同路径拼写"。

standardize 的多处去重（发现源文件、tidy 跨文件合并目标、改名作用域）
原来用 ``os.path.normcase(os.path.realpath(path))``：``normcase`` 只在
Windows 上折叠大小写，macOS（APFS/HFS+ 默认大小写不敏感）上不折叠，而
``realpath`` 也不保证把路径规范成磁盘上的大小写拼写。结果同一个文件以
不同大小写拼写出现时会被当成两个文件：重复处理、diff/staging 里同一文件
两条、``--apply`` 按两种拼写各写一次。

这里改用文件系统身份 ``(st_dev, st_ino)``：NTFS/APFS/HFS+ 都提供 inode，
同一文件的不同拼写（大小写变体、硬链接）得到同一个键。stat 失败或文件
系统不提供 inode（``st_ino == 0``，部分网络共享/瘦文件系统）时退回
``normcase(realpath)`` 路径键，保持原有口径。

本模块只做键计算，不读写文件内容；四个工具包互不导入，也不改
``cxx_tools.common``。
"""

import os


#: 身份键与路径键的标签，放在元组首位，避免两类键互相比较时歧义。
_INODE = "inode"
_PATH = "path"


def _path_key(path):
    """返回降级用的路径键。

    Args:
        path (str): 文件路径。

    Returns:
        tuple: ``("path", normcase(realpath(abspath(path))))``。
    """
    return (_PATH, os.path.normcase(
        os.path.realpath(os.path.abspath(path))))


def file_key(path):
    """返回文件的去重键（优先文件系统身份，取不到时退回路径键）。

    Args:
        path (str): 文件路径。

    Returns:
        tuple: ``("inode", st_dev, st_ino)``；stat 失败或文件系统不提供
        inode 时为 ``("path", 规范化路径)``。两类键都可哈希、可比较，可直接
        作为 dict/set 的键。
    """
    try:
        info = os.stat(path)
    except OSError:
        return _path_key(path)
    inode = getattr(info, "st_ino", 0)
    if not inode:
        # FAT/部分网络共享没有稳定 inode；退回路径键，绝不能把 st_ino==0
        # 当成"所有文件都是同一个"。
        return _path_key(path)
    return (_INODE, getattr(info, "st_dev", 0), inode)


def same_file(left, right):
    """判断两个路径是否指向同一个文件（按身份键，不要求路径存在）。

    Args:
        left (str): 第一个路径。
        right (str): 第二个路径。

    Returns:
        bool: 身份键相同时返回 True；两个不存在的路径按规范化路径比较。
    """
    return file_key(left) == file_key(right)
