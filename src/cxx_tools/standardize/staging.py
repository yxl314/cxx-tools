# -*- coding: utf-8 -*-
"""处理结果暂存、冲突检查和应用。"""

import hashlib
import json
import os
import shutil
import stat
import tempfile

from cxx_tools.common.paths import is_within, is_within_real, same_path

from ..common import host
from .errors import StandardizeError


META_NAME = "meta.json"
META_VERSION = 1
STAGE_NAME = "stage"

#: meta.json 里 ``mode`` 的合法范围：stat.st_mode 的完整位宽（文件类型位 +
#: 权限位）。负数/0/越界只会来自被人工编辑或损坏的元数据，直接 chmod 会把
#: 源码写成不可读（POSIX 上 chmod 0）。权限位全 0 同样拒绝。
_MODE_MAX = 0o177777
_MODE_PERMISSION_MASK = 0o777

#: 暂存区内由工具自己写出的已知产物（除 ``meta.json``/``stage/`` 外）。
#: rename 模式会把日志与备份写进同一个 stage_dir；清空暂存区时必须把它们
#: 当作"本工具产物"，否则用户跑过 `--rename` 后再跑普通模式会被误判为
#: "stage_dir 指向已有目录"。只列**实际会写出**的固定名字：不能按
#: ``rename-`` 前缀放行，否则误配目录里的用户文件（``rename-notes.md``/
#: ``rename.sh``）会被当工具产物递归删除（M6）。
_RENAME_ARTIFACTS = frozenset({
    "rename-backup",        # ``_save_backup`` 的备份目录（含 manifest.json）
    "rename-compile.log",   # ``_save_compile_log`` 的编译判卷输出
    "rename-repairs.log",   # ``_append_repair_log`` 的定点修复明细
})


def _is_stage_area(stage):
    """判断既有目录是否可识别为 cxx-standardize 的暂存区。

    暂存区在每次运行开始都会被清空（``clear_stage``）。如果没有归属判据，
    用户把 ``stage_dir`` 误配成 ``src``/``build`` 时就会先删掉源码/构建产物
    再报错（R3S-2）。这里要求目录里的**每一项**都是本工具自己的产物：

    - ``meta.json``（正常暂存区）或 ``stage/`` 子目录；
    - rename 模式实际写出的固定文件名（:data:`_RENAME_ARTIFACTS`）；
    - 空目录（浮动目录，删除不丢数据）。

    其它形态（含源码文件、构建产物、混进来的任何用户文件）一律拒绝删除，
    由调用方报配置错误。判定按"全部条目都合法"做，不能一看到标记就接受：
    目录里同时有 ``stage/`` 和用户文件时，删/不删不能取决于 ``os.listdir``
    的返回顺序（不同文件系统的顺序不同）。

    Args:
        stage (str): 暂存区绝对路径。

    Returns:
        bool: 可识别为暂存区时返回 True。
    """
    try:
        names = os.listdir(stage)
    except OSError:
        # 读不了就当作"不可识别"：宁可报错也不要盲目 rmtree。
        return False
    # 只认工具自己的产物：``meta.json``、``stage/`` 与 rename 的已知日志/备份。
    # 结果不能依赖 ``os.listdir`` 顺序（不同文件系统/哈希顺序不同）：一条
    # 一条检查，遇到任何非工具产物就拒绝，不能先看到标记就接受——否则目录里
    # 同时有 ``stage/`` 和用户文件时，删/不删取决于列举顺序。
    for name in names:
        if name in (META_NAME, STAGE_NAME):
            continue
        if name in _RENAME_ARTIFACTS:
            continue
        return False
    return True


def _write_temp_file(path, data, mode):
    """在目标文件同目录写入唯一临时文件并返回其路径。

    Args:
        path (str): 目标文件路径（只用来确定临时文件目录）。
        data (bytes): 要写入的字节。
        mode (int): 临时文件权限位（与目标文件一致）。

    Returns:
        str: 临时文件路径。

    Raises:
        OSError: 临时文件无法创建、写入或设置权限；失败后临时文件已删除。
    """
    directory = os.path.dirname(path) or os.curdir
    handle, temporary = tempfile.mkstemp(
        prefix=".cxx-standardize-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        # Windows 的 chmod 只有只读位有意义，失败只影响属性、不影响内容；
        # 平台差异集中在 host.set_file_mode。
        host.set_file_mode(temporary, mode)
    except BaseException:
        _remove_file(temporary)
        raise
    return temporary


def _remove_file(path):
    """尽力删除文件，忽略不存在/无权限等错误。

    Windows 上只读文件不能直接 ``unlink``：``_write_temp_file`` 会把临时
    文件权限设成源文件模式，源文件只读时临时文件也带只读属性，原子替换
    失败后的清理会因 PermissionError 失败，把 ``.cxx-standardize-*.tmp``
    永久留在源码目录（POSIX 上只读位不阻止 unlink，无需处理）。这里在
    Windows 上先去掉只读位再删一次。

    Args:
        path (str): 待删除文件路径。
    """
    try:
        os.unlink(path)
        return
    except OSError:
        pass
    if not host.is_windows():
        return
    try:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)
    except OSError:
        pass


def _clear_readonly_target(path):
    """在 Windows 上清掉目标的只读属性，允许 ``os.replace`` 覆盖。

    Windows 的 ``os.replace`` 不能替换只读目标（POSIX 上只读位不阻止
    rename 覆盖），写回只读源文件时会抛 ``PermissionError``。这里只在
    Windows 且目标确实没有写位时 chmod 一次；POSIX 不做任何修改。

    Args:
        path (str): 即将被替换的目标文件路径。

    Returns:
        bool: 清掉了只读属性时返回 True。
    """
    if not host.is_windows():
        return False
    try:
        if os.stat(path).st_mode & stat.S_IWRITE:
            return False
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        # 清不掉就交给后面的 os.replace 报错；这里不掩盖问题。
        return False
    return True


def write_file_atomic(path, data, mode):
    """原子写回文件：同目录唯一临时文件 + ``os.replace``。

    直接 ``open(path, "wb")`` 被中断（Ctrl-C、磁盘满）会留下截断的源文件；
    同目录临时文件 + 原子替换保证目标要么是旧内容、要么是完整新内容。临时
    文件名由 :func:`tempfile.mkstemp` 排他创建，两个进程同时写不会互相覆盖；
    写入成功前沿用源文件的权限位。

    Windows 上目标只读时先清只读属性再替换（见
    :func:`_clear_readonly_target`）：临时文件按源文件模式创建，替换后新
    文件仍是只读，语义与 POSIX 一致，但不再因目标属性直接失败（V15）。

    Args:
        path (str): 目标文件路径。
        data (bytes): 要写入的字节。
        mode (int): 目标文件权限位（通常取 ``os.stat(path).st_mode``）。

    Raises:
        OSError: 临时文件无法创建/写入、权限设置失败或原子替换失败；失败后
            临时文件已删除，目标文件保持原样。
    """
    temporary = _write_temp_file(path, data, mode)
    try:
        _clear_readonly_target(path)
        os.replace(temporary, path)
    except BaseException:
        _remove_file(temporary)
        raise


def sha256_hex(data):
    """计算字节内容的 SHA-256 十六进制摘要。

    Args:
        data (bytes): 待计算内容。

    Returns:
        str: 十六进制摘要。
    """
    digest = hashlib.sha256()
    digest.update(data)
    return digest.hexdigest()


def _stage_root(cfg):
    """返回暂存区目录并校验安全边界。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: 暂存区绝对路径。

    Raises:
        StandardizeError: stage_dir 不在项目根目录内。
    """
    root = os.path.abspath(cfg["root"])
    stage = os.path.abspath(cfg["stage_dir"])
    if not is_within(root, stage) or stage == root:
        raise StandardizeError(
            "stage_dir must be inside project root: {0}".format(stage))
    # 暂存区会被写入/删除：符号链接指向项目外时 realpath 检查必须拒绝。
    if not is_within_real(root, stage):
        raise StandardizeError(
            "stage_dir must stay inside project root after resolving links: "
            "{0}".format(stage))
    return stage


def clear_stage(cfg):
    """删除上一次运行的暂存区。

    只删除**可识别为本工具暂存区**的目录（见 :func:`_is_stage_area`）：
    ``stage_dir`` 被误配成 ``src``/``build`` 等已有目录时，先报错而不是
    递归删除源码/构建产物。空目录与只含工具自身产物的目录仍会删除，保持
    "每次运行从头开始"的既有语义。

    Args:
        cfg (dict): 完整配置。

    Raises:
        StandardizeError: 暂存区存在但不是暂存区形态（拒绝误删），或无法
            删除。
    """
    stage = _stage_root(cfg)
    if not os.path.isdir(stage):
        return
    if not _is_stage_area(stage):
        raise StandardizeError(
            "stage_dir points to an existing directory that is not a "
            "cxx-standardize stage area: {0}; it would delete files that do "
            "not belong to the tool. Choose a dedicated stage_dir (default "
            "'.standardize') or move/remove that directory manually".format(
                stage))
    try:
        shutil.rmtree(stage)
    except OSError as exc:
        raise StandardizeError(
            "cannot clear stage directory {0}: {1}".format(stage, exc))


def _result_path(cfg, relative_path):
    """返回单个文件在暂存区中的路径。

    Args:
        cfg (dict): 完整配置。
        relative_path (str): 相对项目根目录的路径。

    Returns:
        str: 暂存文件路径。
    """
    return os.path.join(_stage_root(cfg), STAGE_NAME, relative_path)


def save_result(cfg, relative_path, data, original_hash, mode):
    """保存单个处理结果并返回 meta 记录。

    Args:
        cfg (dict): 完整配置。
        relative_path (str): 相对项目根目录的路径。
        data (bytes): 处理后的内容。
        original_hash (str): 原始内容的 SHA-256。
        mode (int): 源文件权限位。

    Returns:
        dict: 写入 meta.json 的记录。

    Raises:
        OSError: 暂存路径无法创建或写入。
    """
    path = _result_path(cfg, relative_path)
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        try:
            os.makedirs(parent)
        except OSError:
            if not os.path.isdir(parent):
                raise
    with open(path, "wb") as stream:
        stream.write(data)
    return {
        "path": relative_path,
        "original_sha256": original_hash,
        "result_sha256": sha256_hex(data),
        "mode": mode,
    }


def write_meta(cfg, entries, failed=None, report_only=None):
    """写入本次暂存区的元数据。

    ``files`` 里只放可应用（进入暂存区）的文件；``report_only`` 记录只进
    diff/报告、不进入可应用暂存的文件（``tidy_apply = false`` 时可能产生）。

    Args:
        cfg (dict): 完整配置。
        entries (list[dict]): 已暂存文件的记录。
        failed (list[dict] | None): 处理失败的文件。
        report_only (list[dict] | None): 只报告不应用的文件记录。

    Returns:
        str: meta.json 路径。
    """
    stage = _stage_root(cfg)
    if not os.path.isdir(stage):
        os.makedirs(stage)
    path = os.path.join(stage, META_NAME)
    data = {
        "version": META_VERSION,
        "root": os.path.abspath(cfg["root"]),
        "files": entries,
        "report_only": report_only or [],
        "failed": failed or [],
    }
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return path


def read_meta(cfg):
    """读取暂存区元数据。

    Args:
        cfg (dict): 完整配置。

    Returns:
        dict | None: 元数据；不存在时为 None。

    Raises:
        StandardizeError: 元数据无法读取或结构非法。
    """
    path = os.path.join(_stage_root(cfg), META_NAME)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as exc:
        raise StandardizeError("cannot read stage metadata: {0}".format(exc))
    if not isinstance(data, dict):
        raise StandardizeError("invalid stage metadata")
    if data.get("version") != META_VERSION:
        raise StandardizeError(
            "unsupported stage metadata version: {0!r}".format(
                data.get("version")))
    for key in ("files", "report_only", "failed"):
        if not isinstance(data.get(key), list):
            raise StandardizeError(
                "invalid stage metadata field: {0}".format(key))
    if not isinstance(data.get("root"), str) or not data["root"]:
        raise StandardizeError("invalid stage metadata root")
    return data


def materialize_check_view(cfg, entries):
    """复制项目并把暂存结果覆盖进去，供外部扩展的 check 使用。

    头文件内部步骤在 check 模式下只写暂存区，外部扩展默认以项目根为 cwd。
    为了让外部 check 看到内部步骤后的内容，这里复制一份项目树并覆盖
    已暂存的文件；调用方负责清理返回的临时目录。

    Args:
        cfg (dict): 完整配置。
        entries (list[dict]): 暂存区文件记录。

    Returns:
        tuple: ``(临时目录, 视图根目录)``。

    Raises:
        StandardizeError: 复制或写入暂存结果失败。
    """
    root = os.path.abspath(cfg["root"])
    temp_dir = tempfile.mkdtemp(prefix="cxx-standardize-check-")
    view_root = os.path.join(temp_dir, "root")
    ignored = {os.path.abspath(cfg["stage_dir"]), os.path.abspath(cfg["build_dir"])}
    ignored.add(os.path.abspath(cfg["diff"]))

    def ignore(directory, names):
        result = []
        for name in names:
            path = os.path.abspath(os.path.join(directory, name))
            if name in (".git", ".hg", ".svn", "__pycache__"):
                result.append(name)
            elif path in ignored:
                result.append(name)
        return result

    try:
        # symlinks=True：与 discover 的"扫描不跟随符号链接"口径一致。默认的
        # symlinks=False 会把链接目标内容复制进来（链接环直接报错、指向大
        # 目录时拷贝爆炸），还会让 check 视图与项目真实结构不一致。
        shutil.copytree(root, view_root, ignore=ignore, symlinks=True)
        for entry in entries:
            relative = entry["path"]
            staged = _result_path(cfg, relative)
            with open(staged, "rb") as stream:
                data = stream.read()
            target = os.path.join(view_root, relative)
            parent = os.path.dirname(target)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            with open(target, "wb") as stream:
                stream.write(data)
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise StandardizeError(
            "cannot create extension check view: {0}".format(exc))
    return temp_dir, view_root


def _validated_entry(entry, root):
    """校验 meta.json 的单条记录并返回应用所需字段。

    暂存区 meta.json 可能被人工编辑或损坏：字段缺失、类型不对、路径越出
    项目根时都必须转成统一的 StandardizeError，不能让 KeyError traceback
    冒到用户面前，也不能把文件写到项目根之外。

    Args:
        entry (object): meta.json 中的一条文件记录。
        root (str): 项目根目录（绝对路径）。

    Returns:
        tuple: ``(relative, target, original_sha256, result_sha256, mode)``。

    Raises:
        StandardizeError: 记录结构非法或路径越界。
    """
    if not isinstance(entry, dict):
        raise StandardizeError("invalid entry in stage metadata")
    relative = entry.get("path")
    if (not isinstance(relative, str) or not relative
            or relative in (os.curdir, os.pardir)):
        raise StandardizeError("invalid path in stage metadata")
    target = os.path.abspath(os.path.join(root, relative))
    if not is_within(root, target):
        raise StandardizeError(
            "staged path escapes project root: {0}".format(relative))
    # 目标路径可能经过项目内的符号链接：写回前按 realpath 再确认一次，
    # 避免通过 link/ 形式的暂存路径把文件写到项目外。
    if not is_within_real(root, target):
        raise StandardizeError(
            "staged path escapes project root after resolving links: "
            "{0}".format(relative))
    original_hash = entry.get("original_sha256")
    result_hash = entry.get("result_sha256")
    if not isinstance(original_hash, str) or not isinstance(result_hash, str):
        raise StandardizeError(
            "invalid hash fields in stage metadata: {0}".format(relative))
    try:
        mode = int(entry["mode"])
    except (KeyError, TypeError, ValueError):
        raise StandardizeError(
            "invalid mode in stage metadata: {0}".format(relative))
    if (mode <= 0 or mode > _MODE_MAX
            or not mode & _MODE_PERMISSION_MASK):
        # 被破坏的 meta 可把源码写成 0 权限（POSIX chmod 0）或依赖平台行为
        # 的负值；在写任何文件之前就拒绝（L1）。
        raise StandardizeError(
            "invalid mode in stage metadata: {0}: {1!r}".format(
                relative, entry["mode"]))
    return relative, target, original_hash, result_hash, mode


def apply_stage(cfg):
    """把暂存结果应用到源码。

    所有文件先做原始 hash 和暂存结果 hash 校验，再统一应用；任何冲突都会
    阻止写入，避免部分应用。

    Args:
        cfg (dict): 完整配置。

    Returns:
        int: 应用的文件数量。

    Raises:
        StandardizeError: 暂存区缺失、元数据损坏、路径越界、结果校验失败
            或写回失败。
    """
    meta = read_meta(cfg)
    if meta is None:
        raise StandardizeError(
            "no staged result; run standardize without --apply first")
    if meta.get("failed"):
        raise StandardizeError(
            "previous run had failed files; refusing to apply")
    root = os.path.abspath(cfg["root"])
    if not same_path(os.path.abspath(meta["root"]), root):
        raise StandardizeError(
            "stage metadata belongs to another project: {0}".format(
                meta["root"]))
    entries = meta["files"]
    conflicts = []
    payload = []
    for entry in entries:
        relative, target, original_hash, result_hash, mode = (
            _validated_entry(entry, root))
        staged = _result_path(cfg, relative)
        if not os.path.isfile(staged):
            raise StandardizeError(
                "staged file is missing: {0}".format(relative))
        with open(staged, "rb") as stream:
            data = stream.read()
        if sha256_hex(data) != result_hash:
            raise StandardizeError(
                "staged file was modified: {0}".format(relative))
        if not os.path.isfile(target):
            conflicts.append(relative + " (missing)")
            continue
        with open(target, "rb") as stream:
            original_data = stream.read()
        if sha256_hex(original_data) != original_hash:
            conflicts.append(relative + " (modified)")
            continue
        original_mode = os.stat(target).st_mode
        payload.append(
            (relative, target, data, mode, original_data, original_mode))

    if conflicts:
        raise StandardizeError(
            "source changed after staging; refusing to apply:\n  " +
            "\n  ".join(conflicts))

    # 两阶段写回：先为全部文件准备好同目录临时文件（只写新内容，不动源码），
    # 全部成功后再统一 os.replace。这样"准备"阶段失败不会碰源码；提交阶段
    # 极少数失败（权限/只读挂载在 replace 时才暴露）按已替换文件逆序用
    # apply 前读到的原始字节回滚，避免留下半应用状态。
    prepared = []
    try:
        for relative, target, data, mode, _old, _old_mode in payload:
            prepared.append(
                (relative, target, data, mode,
                 _write_temp_file(target, data, mode)))
    except BaseException as exc:
        for _relative, _target, _data, _mode, temporary in prepared:
            _remove_file(temporary)
        if not isinstance(exc, OSError):
            raise
        relative = payload[len(prepared)][0]
        raise StandardizeError(
            "cannot write {0}: {1}".format(relative, exc))

    try:
        for index, item in enumerate(prepared):
            # Windows 上只读目标不能被 os.replace 覆盖：提交前先清只读位
            # （POSIX 上是空操作）。临时文件按源 mode 创建，替换后新文件
            # 仍是只读，语义与写回前一致（V15）。
            _clear_readonly_target(item[1])
            os.replace(item[4], item[1])
    except BaseException as exc:
        # prepared 与 payload 顺序一一对应：前 index 个已经替换成功。
        relative = payload[index][0]
        failures = []
        for done in reversed(range(index)):
            original = payload[done]
            try:
                write_file_atomic(original[1], original[4], original[5])
            except OSError as rollback_exc:
                failures.append("{0} ({1})".format(
                    original[0], rollback_exc))
        for item in prepared:
            if os.path.isfile(item[4]):
                _remove_file(item[4])
        if not isinstance(exc, OSError):
            # 中断（Ctrl-C 等）：已回滚，按原异常继续向上传播。
            raise
        if failures:
            raise StandardizeError(
                "cannot write {0}: {1}; rollback failed for: {2}".format(
                    relative, exc, ", ".join(failures)))
        raise StandardizeError(
            "cannot write {0}: {1}; already written files were rolled "
            "back".format(relative, exc))
    return len(payload)
