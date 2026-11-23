# -*- coding: utf-8 -*-
"""单个源文件的 clang-tidy/clang-format 处理。"""

import os

from . import staging
from .extensions import BUILTIN_EXTENSIONS
from .formatting import format_text
from .tidy_fixit import tidy_file
from .errors import StandardizeError


def _read_bytes(path):
    """读取文件字节。

    Args:
        path (str): 文件路径。

    Returns:
        bytes: 文件内容。
    """
    with open(path, "rb") as stream:
        return stream.read()


def _decode(data, path):
    """把源文件字节解码为 UTF-8 文本。

    Args:
        data (bytes): 源文件内容。
        path (str): 源文件路径，仅用于错误信息。

    Returns:
        str: 解码后的文本。

    Raises:
        StandardizeError: 内容不是合法 UTF-8。
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StandardizeError(
            "source is not UTF-8: {0}: {1}".format(path, exc))


def _failed(relative_path, error):
    """构造"这个文件处理失败"的结果。

    Args:
        relative_path (str): 相对项目根目录的路径。
        error (Exception | str): 失败原因。

    Returns:
        dict: 处理结果字典。
    """
    return {
        "path": relative_path,
        "ok": False,
        "changed": False,
        "error": str(error),
    }


def _apply_builtin_extensions(cfg, path, current_text, extension_stats):
    """按配置顺序执行内置头文件扩展。

    内置扩展只处理头文件；``order_header_sections`` 需要重新跑一次
    clang-format 归一化，``align_comments`` 不能出现在其它内置扩展之前。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        current_text (str): 当前文本。
        extension_stats (dict): 收集各内置扩展统计的字典。

    Returns:
        str: 扩展处理后的文本。
    """
    for spec in cfg.get("extensions", []):
        if spec.get("kind") != "builtin":
            continue
        meta = BUILTIN_EXTENSIONS[spec["name"]]
        if not path.lower().endswith(meta["suffixes"]):
            continue
        stats_transform = meta.get("stats_transform")
        if stats_transform is not None:
            current_text, stats = stats_transform(
                current_text, **spec["options"])
            extension_stats[spec["name"]] = stats
        else:
            current_text = meta["transform"](current_text, **spec["options"])
        if meta["needs_format_after"] and cfg.get("format", False):
            current_text = format_text(cfg, path, current_text)
    return current_text


def _stage_record(before, after, applied):
    """构造单个处理阶段的归因记录。

    Args:
        before (str): 进入该阶段前的文本。
        after (str): 该阶段处理后的文本。
        applied (bool): 该阶段结果是否进入可应用暂存。

    Returns:
        dict: 含 changed、before_sha256、after_sha256、applied。
    """
    return {
        "changed": before != after,
        "before_sha256": staging.sha256_hex(before.encode("utf-8")),
        "after_sha256": staging.sha256_hex(after.encode("utf-8")),
        "applied": applied,
    }


def _apply_plain_pipeline(cfg, path, text, extension_stats):
    """执行 format + 内置扩展（不含 tidy），供 tidy_apply=false 时算可应用文本。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        text (str): 起始文本（原始内容）。
        extension_stats (dict): 收集内置扩展统计的字典。

    Returns:
        str: format + 内置扩展处理后的文本。

    Raises:
        StandardizeError: clang-format 或扩展执行失败。
    """
    current = text
    if cfg.get("format", False):
        current = format_text(cfg, path, current)
    return _apply_builtin_extensions(cfg, path, current, extension_stats)


def process_file(cfg, path, relative_path, compile_dir):
    """处理一个文件并返回结果字典。

    tidy 只读取导出 fix 并在内存中应用，clang-format 从 stdin 读取；整个
    过程不写源文件，最终结果只写入暂存区。未执行 --apply 时源码不会改变，
    也不会顺带修改被 include 的第三方或 Qt 头文件。

    ``tidy_apply = false`` 时 tidy 的修复只进入 diff/报告，不进入可应用暂存：
    这里会额外计算一份"跳过 tidy"的 format + 扩展结果作为暂存内容，并在
    结果里分别给出报告的 result 与可应用的 apply_result。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        relative_path (str): 相对项目根目录的路径。
        compile_dir (str | None): compile_commands.json 所在目录。

    Returns:
        dict: 含 path、ok、changed（diff/报告是否变化）、apply_changed
        （是否有可应用变化）、original/result（报告文本）、entry（可应用
        暂存的 meta 记录，可能为 None）、stages（各阶段归因）、extensions。

    Raises:
        StandardizeError: 源文件不是 UTF-8。
    """
    original_bytes = _read_bytes(path)
    original_text = _decode(original_bytes, path)
    original_hash = staging.sha256_hex(original_bytes)
    mode = os.stat(path).st_mode
    current_text = original_text
    extension_stats = {}
    stages = {}
    use_tidy = cfg["tidy"]
    use_format = cfg["format"]
    tidy_apply = bool(cfg.get("tidy_apply", True))

    if use_tidy:
        before_tidy = current_text
        try:
            current_text = _decode(
                tidy_file(cfg, path, compile_dir), path)
        except StandardizeError as exc:
            return _failed(relative_path, exc)
        stages["tidy"] = _stage_record(
            before_tidy, current_text, applied=tidy_apply)

    if use_format:
        before_format = current_text
        try:
            current_text = format_text(cfg, path, current_text)
        except StandardizeError as exc:
            return _failed(relative_path, exc)
        stages["format"] = _stage_record(
            before_format, current_text, applied=True)

    before_extensions = current_text
    try:
        current_text = _apply_builtin_extensions(
            cfg, path, current_text, extension_stats)
    except StandardizeError as exc:
        return _failed(relative_path, exc)
    except Exception as exc:
        return _failed(relative_path, exc)
    stages["extensions"] = _stage_record(
        before_extensions, current_text, applied=True)

    reported_text = current_text
    changed = reported_text != original_text

    apply_text = reported_text
    if use_tidy and not tidy_apply:
        # tidy 不进入可应用暂存：从原始内容重新执行 format + 内置扩展。
        try:
            apply_text = _apply_plain_pipeline(
                cfg, path, original_text, {})
        except StandardizeError as exc:
            return _failed(relative_path, exc)
        except Exception as exc:
            return _failed(relative_path, exc)
    apply_changed = apply_text != original_text

    entry = None
    if apply_changed:
        entry = staging.save_result(
            cfg, relative_path, apply_text.encode("utf-8"),
            original_hash, mode)
        entry["stages"] = stages
        entry["applied"] = True

    return {
        "path": relative_path,
        "ok": True,
        "changed": changed,
        "apply_changed": apply_changed,
        "original": original_text,
        "original_sha256": original_hash,
        "result": reported_text,
        "apply_result": apply_text if apply_changed else None,
        "entry": entry,
        "stages": stages,
        "extensions": extension_stats,
    }
