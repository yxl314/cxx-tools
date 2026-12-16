# -*- coding: utf-8 -*-
"""文件系统操作：复制（含符号链接策略）、删除与可执行文件扫描。

四个工具共用；目录创建只在 :mod:`cxx_tools.common.paths` 定义（本模块内部
用 ``paths.ensure_dir``，不转出该名字），平台差异在
:mod:`cxx_tools.common.host`。
"""

import errno
import os
import re
import shutil
import stat
import sys
import time

from . import host, paths


# 共享库/中间产物的文件名：``libfoo.so``、带版本后缀的 ``libfoo.so.1`` /
# ``libfoo.so.1.2.3``，以及静态库与目标文件。共享库通常带可执行位，只按
# ``.so`` 精确后缀判断会漏掉版本化文件名（Linux 上由 ldconfig 生成的
# ``libfoo.so.N`` 很常见），把库当成可执行产物。
_LIBRARY_NAME_RE = re.compile(r"\.(?:so(?:\.\d+)*|a|o|dylib|dll)$")


def _is_library_name(name):
    """判断文件名是否是库或中间产物（不应算作可执行文件）。

    Args:
        name (str): 文件名（不含目录）。

    Returns:
        bool: 是共享库/静态库/目标文件时返回 True。
    """
    return _LIBRARY_NAME_RE.search(name.lower()) is not None


#: Windows 重解析点标签：junction 是 MOUNT_POINT，符号链接是 SYMLINK（后者
#: 由 ``os.path.islink`` 处理，不能当 junction）。标准库 ``stat`` 不导出
#: ``IO_REPARSE_TAG_*`` 常量，Python ≤3.11 的 ``lstat`` 兜底只能用 SDK 字面量
#: （旧实现 ``getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0)`` 恒取 0，
#: 导致兜底分支永远判不出 junction）。
_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_REPARSE_TAG_SYMLINK = 0xA000000C

#: 文件属性：重解析点。``stat`` 在 Windows 上导出同名常量，这里保留字面量
#: 兜底（非 Windows 平台没有该常量）。
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(
    stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_junction_attributes(file_attributes, reparse_tag) -> bool:
    """按 ``lstat`` 的文件属性与重解析标签判断是否是 junction（纯函数）。

    Args:
        file_attributes (int): ``st_file_attributes``（缺失时传 0）。
        reparse_tag (int): ``st_reparse_tag``（缺失时传 0）。

    Returns:
        bool: 带 reparse 属性且标签为 MOUNT_POINT 时返回 True；符号链接
        （SYMLINK 标签）、普通文件/目录都返回 False。
    """
    return bool(file_attributes & _FILE_ATTRIBUTE_REPARSE_POINT) and (
        reparse_tag == _REPARSE_TAG_MOUNT_POINT)


def _is_junction(path) -> bool:
    """判断路径是否是 Windows directory junction（重解析点）。

    Windows 上 ``mklink /J`` 创建的 junction 在 ``os.path.islink`` 看来不是
    符号链接（``isdir`` 为 True），但语义上同样是「目录链接」：删除只能删
    链接本身、复制不能无条件当普通目录、扫描不能走进去。Python 3.12+ 有
    ``os.path.isjunction``；更老的解释器按 ``lstat`` 的重解析标签兜底，
    判定逻辑与属性标签的纯函数 :func:`_is_junction_attributes` 共用一份。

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
    return _is_junction_attributes(
        getattr(info, "st_file_attributes", 0),
        getattr(info, "st_reparse_tag", 0))


def _is_directory_link(path) -> bool:
    """判断路径是否是「目录链接」：POSIX 符号链接或 Windows junction。

    ``os.path.islink`` 只覆盖符号链接；Windows 上最常见的目录链接形态是
    junction，必须用 :func:`_is_junction` 补齐，否则删除/复制/扫描会把它当
    普通目录（删除抛错、复制整树解引用、扫描走进环）。

    Args:
        path (str): 待判定路径。

    Returns:
        bool: 是目录链接返回 True。
    """
    return os.path.islink(path) or _is_junction(path)


def _copy_dangling_link(source, destination) -> bool:
    """把悬空的符号链接原样复制成链接。

    悬空链接没有实体内容可复制（``shutil.copy2`` 跟随链接会抛
    ``FileNotFoundError``）；相对/绝对链接都无法在目标位置自足解析，但保留
    链接本身仍比让打包主路径以 traceback 中止合理。目标位置已存在时先清掉
    （与 :func:`_keep_symbolic_link` 重建链接的语义一致）。

    Args:
        source (str): 源路径；不是悬空符号链接时返回 False。
        destination (str): 目标路径。

    Returns:
        bool: 已在目标位置创建链接返回 True。

    Raises:
        OSError: 平台不允许创建链接（例如 Windows 未开开发者模式）时抛出
            带源/目标路径与链接目标的明确错误，而不是让调用方只看到
            ``FileNotFoundError``。
    """
    if not os.path.islink(source) or os.path.exists(source):
        return False
    target = os.readlink(source)
    if os.path.lexists(destination):
        if os.path.isdir(destination) and not os.path.islink(destination):
            shutil.rmtree(destination)
        else:
            os.unlink(destination)
    try:
        os.symlink(target, destination)
    except OSError as exc:
        raise OSError(
            exc.errno or errno.EIO,
            "copy_file: cannot preserve dangling symbolic link "
            "{0} -> {1} (target {2!r}): {3}".format(
                source, destination, target, exc),
            str(source)) from exc
    return True


def _keep_symbolic_link(source, destination):
    """把"搬到新位置仍能解开"的相对符号链接保留在目标位置。

    只保留相对链接（`/bin/true -> gnutrue` 这种）：绝对链接只指向构建机的
    路径，包到目标机上必然悬空，还会把构建机路径泄漏进产物；相对链接在新的
    目录里也可能悬空，只有链接目标在目标位置已经存在时才保留。

    Args:
        source (str): 源路径；不是目录链接（符号链接/junction）时返回 False。
        destination (str): 目标路径。

    Returns:
        bool: 已在目标位置创建链接返回 True；应跟随链接复制实体时返回 False。
    """
    if not _is_directory_link(source):
        return False
    try:
        target = os.readlink(source)
    except OSError:
        # junction 在部分解释器上无法 readlink；无法判断相对/绝对与目标
        # 是否存在时按「不能保留」处理（解引用复制实体）。
        return False
    # 绝对链接只在构建机上成立，搬进包里会变成指向宿主路径的悬空链接，
    # 同时把构建机路径泄漏进产物。只有相对链接才可能随目录一起搬走。
    if os.path.isabs(target):
        return False
    probe = os.path.join(os.path.dirname(destination), target)
    if not os.path.exists(probe):
        return False
    if os.path.lexists(destination):
        os.unlink(destination)
    try:
        os.symlink(target, destination)
        return True
    except OSError:
        # Windows 创建符号链接需要管理员权限或开发者模式；包不能依赖这个
        # 前提，退化为复制实体（语义仍正确）。
        return False


def copy_file(source, destination):
    """复制文件；能在新位置自足解析的相对符号链接保留，其余复制实体。

    只保留"搬过去还能解开"的相对链接。相对链接（`/bin/true -> gnutrue` 这种）
    搬到另一个目录后指向的是新目录里的同名文件，那里通常什么都没有——链接
    悬空，而下游（ldd / readelf / patchelf）会对着不存在的路径报"No such
    file"，报错位置离真正的原因隔了好几层。绝对链接更不能保留：它只指向构建机
    的路径，包到目标机上必然悬空，还会把构建机路径泄漏进产物。这两种情况都
    跟随链接复制实体：包里的文件必须自足，不能指望包外的路径。

    Args:
        source (str): 源文件路径。
        destination (str): 目标文件路径。
    """
    # Windows 长路径（≥260）的复制/建链接同样需要 \\?\ 前缀；入口统一
    # 扩展后，内部的读源、建目录、复制都落在长路径 API 上。
    source = paths.extend_path(source)
    destination = paths.extend_path(destination)
    paths.ensure_dir(os.path.dirname(destination))
    if _copy_dangling_link(source, destination):
        return
    if not _keep_symbolic_link(source, destination):
        # 解开链接：copy2 默认跟随链接，复制到的是实体内容。
        shutil.copy2(source, destination)


def _cycle_error(path):
    """构造"目录链接构成环"的错误。

    Args:
        path (str): 造成环的链接（或它指向的真实路径）。

    Returns:
        OSError: ``errno.ELOOP`` 的错误，便于调用方按 errno 识别。
    """
    return OSError(errno.ELOOP,
                   "copy_tree: symbolic link cycle: {0}".format(path),
                   str(path))


def _copy_directory_entity(child, current_real, target, active):
    """把目录链接指向的真实目录树复制成实体，并拦截自环/祖先环。

    解引用目录链接等价于把链接目标整棵树再复制一遍；如果目标就是当前递归链
    上的目录（自环），或包含当前正在复制的目录（祖先环），复制会无限递归。
    旧实现是瞬间失败（``IsADirectoryError``），不能退化成先写坏几百层目录再
    以 ``ENAMETOOLONG``/``RecursionError`` 收场。

    Args:
        child (str): 源树里的目录链接路径。
        current_real (str): 链接所在目录的 ``realpath``。
        target (str): 目标路径。
        active (set[str]): 当前递归链上的目录 ``realpath`` 集合。

    Raises:
        OSError: 链接指回当前递归链或包含当前目录（``errno.ELOOP``）。
    """
    real_target = os.path.realpath(child)
    if real_target in active or paths.is_within_real(real_target, current_real):
        raise _cycle_error(child)
    _copy_tree(real_target, target, active)


def _copy_tree(source, destination, active):
    """``copy_tree`` 的递归实现：``active`` 记录当前递归链的真实目录路径。

    Args:
        source (str): 源目录。
        destination (str): 目标目录。
        active (set[str]): 当前递归链上各目录的 ``realpath``，用于识别链接环。

    Raises:
        OSError: 目录链接指向当前递归链或包含当前目录（``errno.ELOOP``）。
    """
    real_source = os.path.realpath(source)
    if real_source in active:
        raise _cycle_error(real_source)
    active.add(real_source)
    try:
        paths.ensure_dir(destination)
        for name in os.listdir(source):
            child = os.path.join(source, name)
            target = os.path.join(destination, name)
            if _is_directory_link(child):
                if os.path.isdir(child):
                    # 目标位置可能还留着上一次复制解引用出来的实体目录；
                    # 重建链接前先清掉，否则 os.unlink 会抛 IsADirectoryError。
                    if (os.path.isdir(target)
                            and not _is_directory_link(target)):
                        _remove_tree_with_retry(target)
                    if not _keep_symbolic_link(child, target):
                        _copy_directory_entity(
                            child, real_source, target, active)
                else:
                    copy_file(child, target)
            elif os.path.isdir(child):
                _copy_tree(child, target, active)
            else:
                copy_file(child, target)
    finally:
        active.discard(real_source)


def copy_tree(source, destination):
    """递归复制目录内容，逐项沿用 :func:`copy_file` 的符号链接策略。

    目录树里的链接与单文件复制必须是同一套判定（相对且可自足才保留，绝对
    链接解引用），``shutil.copytree`` 的 ``symlinks`` 开关表达不了这个策略，
    因此按目录逐项复制。指向目录的符号链接同样按这套策略处理：能保留就保留
    链接，否则把链接指向的真实目录整棵树复制成实体——不能交给
    :func:`copy_file`（``shutil.copy2`` 对目录抛 ``IsADirectoryError``，
    整个打包会中止并留下半成品）。

    解引用目录链接时维护一条"正在复制的真实路径"链：链接指回自身或祖先
    （绝对链接自环/祖先环）会让复制无限递归，命中时立即抛 ``OSError``
    （``errno.ELOOP``），不会先在目标目录里写出几百层嵌套再失败。Windows
    junction 与符号链接同一套策略（``_is_directory_link``）。复制失败且目标
    目录是本次新建时把它清理掉，不给调用方留半成品。

    Args:
        source (str): 源目录。
        destination (str): 目标目录。

    Raises:
        OSError: 目录符号链接构成环（``errno.ELOOP``）。
    """
    # 长路径入口统一加 \\?\ 前缀（子路径由 os.path.join 继承前缀）。
    source = paths.extend_path(source)
    destination = paths.extend_path(destination)
    created = not os.path.lexists(destination)
    try:
        _copy_tree(source, destination, set())
    except OSError:
        # 复制失败时不给调用方留半成品目录（只在本次新建了目标时清理；
        # 已存在的目标可能含调用方原有内容，不能整目录删掉）。
        if created:
            try:
                _remove_tree_with_retry(destination)
            except OSError:
                pass
        raise


#: 删除文件/目录树的有限重试次数与间隔。Windows 上只读属性、杀毒/索引服务
#: 的瞬时句柄占用都会让删除以 PermissionError 失败，稍后重试即可；只读属性
#: 在重试前显式清掉（POSIX 上删除只读文件不依赖文件自身写权限）。
_REMOVE_ATTEMPTS = 3
_REMOVE_RETRY_DELAY = 0.05


def _clear_readonly(path):
    """尽力清掉只读属性：仅 Windows 上删除只读文件会报 PermissionError。

    POSIX 上 ``unlink`` 是否成功只取决于父目录权限，与文件自身权限位无关：
    删除失败（典型是父目录不可写）时对文件 ``chmod(S_IWRITE)`` 不但没用，
    还会把文件权限改坏（``0o644`` → ``0o200``，丢掉读/执行位），留下与
    删除失败无关的副作用。因此 POSIX 上什么都不做，把失败原样交给重试逻辑。

    Args:
        path (str): 文件或目录路径。
    """
    if not host.is_windows():
        return
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass


def _rmtree_error_hook(func, path, exc):
    """rmtree 单项删除失败时的回调：只读属性导致失败时清掉再删一次。

    Args:
        func (callable): rmtree 内部失败的函数（``os.unlink``/``os.rmdir`` 等）。
        path (str): 失败路径。
        exc (BaseException): 失败原因。
    """
    if isinstance(exc, PermissionError):
        _clear_readonly(path)
        func(path)
        return
    raise exc


def _rmtree_options():
    """按解释器版本返回 rmtree 的错误回调关键字参数。

    Returns:
        dict: ``{"onexc": ...}``（3.12+）或 ``{"onerror": ...}``（3.11）。
    """
    if sys.version_info >= (3, 12):
        def onexc(func, path, exc):
            _rmtree_error_hook(func, path, exc)
        return {"onexc": onexc}

    def onerror(func, path, exc_info):
        _rmtree_error_hook(func, path, exc_info[1])
    return {"onerror": onerror}


def _remove_file_with_retry(path):
    """删除单文件：只读属性/瞬时占用时清只读并有限重试。

    Args:
        path (str): 文件路径。

    Raises:
        PermissionError: 重试耗尽后仍无法删除。
    """
    for attempt in range(_REMOVE_ATTEMPTS):
        try:
            os.unlink(path)
            return
        except PermissionError:
            if attempt + 1 >= _REMOVE_ATTEMPTS:
                raise
            _clear_readonly(path)
            time.sleep(_REMOVE_RETRY_DELAY)


def _remove_tree_with_retry(path):
    """删除目录树：只读/占用项清只读属性并有限重试。

    Args:
        path (str): 目录路径。

    Raises:
        PermissionError: 重试耗尽后仍无法删除。
    """
    options = _rmtree_options()
    for attempt in range(_REMOVE_ATTEMPTS):
        try:
            shutil.rmtree(path, **options)
            return
        except PermissionError:
            if attempt + 1 >= _REMOVE_ATTEMPTS:
                raise
            time.sleep(_REMOVE_RETRY_DELAY)


def write_text(path, text, encoding="utf-8", newline=None):
    r"""把文本写入文件（Windows 长路径自动加 ``\\?\`` 前缀）。

    与 ``Path.write_text`` 的差别只在长路径：Windows 上目标路径 ≥260 字符时
    普通 ``open`` 会失败，这里走扩展路径。父目录需调用方自行创建（与本模块
    其它写操作的调用约定一致）。

    Args:
        path (str | os.PathLike): 目标文件路径。
        text (str): 要写入的文本。
        encoding (str): 文本编码，默认 UTF-8。
        newline (str | None): 换行转换，语义同内置 ``open``。
    """
    with open(paths.extend_path(path), "w", encoding=encoding,
              newline=newline) as stream:
        stream.write(text)


def remove_tree(path):
    """删除文件、符号链接或目录树；不存在时忽略。

    入口先把路径规范成绝对路径、去掉结尾分隔符：``os.path.isdir("link/")``
    会解引用符号链接（而 ``islink("link/")`` 返回 False），带尾斜杠的目录
    链接会被当成目录走 ``rmtree``，把链接目标的内容清空——那是越界删除。
    ``abspath`` 只做词法规范、不解析链接本身，因此链接仍只删链接。Windows
    junction 不被 ``os.path.islink`` 识别，用 ``os.rmdir`` 只删除重解析点
    本身（``shutil.rmtree`` 会对它抛 "Cannot call rmtree on a symbolic
    link"）。

    Args:
        path (str): 待删除的路径。
    """
    path = os.fspath(path)
    if not path:
        return
    path = os.path.abspath(path)
    # Windows 长路径（≥260）的删除需要 \\?\ 前缀；islink/isdir/junction
    # 判定都基于扩展后的同一形态，避免混用两种路径写法。
    target = paths.extend_path(path)
    if os.path.islink(target):
        os.unlink(target)
    elif _is_junction(target):
        # Windows junction：os.rmdir 只删除重解析点本身，不触碰目标目录
        # 内容（rmtree 会抛 "Cannot call rmtree on a symbolic link"）。
        os.rmdir(target)
    elif os.path.isdir(target):
        _remove_tree_with_retry(target)
    elif os.path.lexists(target):
        # 只读文件（Windows）先清属性再删，杀软瞬时占用有限重试。
        _remove_file_with_retry(target)


def find_executables(root):
    """递归找出目录下所有可执行文件，按"路径最短优先"排序。

    Builder 找构建产物、Stager 找安装结果，两边要的是同一件事：目录里哪些
    文件是可执行的、且不是库或中间产物。POSIX 上按可执行位判定并排除共享库
    （含带版本后缀的 ``libfoo.so.1``）、静态库与 ``.o``；Windows 上
    ``os.access`` 的 ``X_OK`` 没有 POSIX 语义，改为按 ``.exe`` 扩展名判定。
    排序规则（短路径优先）只有一份。Windows junction 按目录链接剪枝：
    ``os.walk`` 会走进 junction（成环时输出随层级爆炸、指向外部时越出根）。

    Args:
        root (str): 搜索根目录。

    Returns:
        list[str]: 可执行文件路径，路径短的在前。
    """
    windows = host.is_windows()
    found = []
    for base, dirs, files in os.walk(root):
        # Windows junction 不是 islink，os.walk 会走进去（成环时重复项随层级
        # 增长、指向外部目录时把外部产物当构建产物）；显式剪枝，不越过根。
        dirs[:] = [name for name in dirs
                   if not _is_directory_link(os.path.join(base, name))]
        for name in files:
            path = os.path.join(base, name)
            if not os.path.isfile(path):
                continue
            if windows:
                if not name.lower().endswith(".exe"):
                    continue
            else:
                if not os.access(path, os.X_OK):
                    continue
                if _is_library_name(name):
                    continue
            found.append(path)
    found.sort(key=lambda item: (len(item), item))
    return found
