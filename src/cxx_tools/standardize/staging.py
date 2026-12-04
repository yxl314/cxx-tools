# -*- coding: utf-8 -*-
"""处理结果暂存、冲突检查和应用。"""

import hashlib
import json
import os
import shutil
import tempfile

from cxx_tools.common.paths import is_within, is_within_real, same_path

from ..common import host
from .errors import StandardizeError


META_NAME = "meta.json"
META_VERSION = 1
STAGE_NAME = "stage"


def write_file_atomic(path, data, mode):
    """原子写回文件：同目录唯一临时文件 + ``os.replace``。

    直接 ``open(path, "wb")`` 被中断（Ctrl-C、磁盘满）会留下截断的源文件；
    同目录临时文件 + 原子替换保证目标要么是旧内容、要么是完整新内容。临时
    文件名由 :func:`tempfile.mkstemp` 排他创建，两个进程同时写不会互相覆盖；
    写入成功前沿用源文件的权限位。

    Args:
        path (str): 目标文件路径。
        data (bytes): 要写入的字节。
        mode (int): 目标文件权限位（通常取 ``os.stat(path).st_mode``）。

    Raises:
        OSError: 临时文件无法创建/写入、权限设置失败或原子替换失败；失败后
            临时文件已删除，目标文件保持原样。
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
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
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

    Args:
        cfg (dict): 完整配置。

    Raises:
        StandardizeError: 暂存区存在但无法删除。
    """
    stage = _stage_root(cfg)
    if os.path.isdir(stage):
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


def _current_hash(path):
    """读取当前源文件并返回 SHA-256。

    Args:
        path (str): 源文件路径。

    Returns:
        str: 十六进制摘要。
    """
    with open(path, "rb") as stream:
        return sha256_hex(stream.read())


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
        shutil.copytree(root, view_root, ignore=ignore)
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
        if _current_hash(target) != original_hash:
            conflicts.append(relative + " (modified)")
            continue
        payload.append((relative, target, data, mode))

    if conflicts:
        raise StandardizeError(
            "source changed after staging; refusing to apply:\n  " +
            "\n  ".join(conflicts))

    for relative, target, data, mode in payload:
        try:
            write_file_atomic(target, data, mode)
        except OSError as exc:
            raise StandardizeError(
                "cannot write {0}: {1}".format(relative, exc))
    return len(payload)
