# -*- coding: utf-8 -*-
"""单个源文件的 clang-tidy/clang-format 与头文件内部步骤处理。"""

import os

from . import staging
from .errors import StandardizeError
from .header_steps.align_comments import transform_with_stats as align_comments
from .header_steps.order_header_sections import (
    transform_with_stats as order_header_sections)
from .formatting import format_text
from .tidy_fixit import tidy_file


# 头文件内部步骤只处理这些后缀；两个步骤的执行顺序固定，不可配置。
HEADER_SUFFIXES = (".h", ".hpp")


def header_steps_enabled(cfg):
    """返回本次运行是否执行头文件内部步骤。

    只有 ``[standardize].header_steps = true`` 与 ``format = true`` 同时
    成立时才执行；默认关闭，避免未显式开启的项目被重排类成员（可能影响
    ABI）。``--no-format``/``format = false`` 时无论开关如何都跳过。

    Args:
        cfg (dict): 完整配置。

    Returns:
        bool: 是否执行 ``order_header_sections`` 与 ``align_comments``。
    """
    return (bool(cfg.get("header_steps", False)) and
            bool(cfg.get("format", False)))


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


def _is_header(path):
    """判断路径是否是内部步骤处理的目标头文件。

    Args:
        path (str): 源文件绝对路径。

    Returns:
        bool: 后缀为 ``.h``/``.hpp`` 时返回 True。
    """
    return path.lower().endswith(HEADER_SUFFIXES)


def _apply_header_steps(cfg, path, text, header_stats):
    """执行头文件内部步骤（clang-format 之后、流水线末尾）。

    只处理 ``.h``/``.hpp``：``order_header_sections`` 重排类成员区后重新跑
    一次 clang-format 归一化，再由 ``align_comments`` 对齐注释。两个步骤都
    使用固定参数（``tab_width = 4``、``use_tabs = False``），不读取配置；
    ``align_comments`` 之后不再运行 formatter。

    Args:
        cfg (dict): 完整配置（调用方保证 ``header_steps_enabled`` 为真）。
        path (str): 源文件绝对路径。
        text (str): clang-format 处理后的文本。
        header_stats (dict): 收集各内部步骤统计的字典。

    Returns:
        str: 内部步骤处理后的文本。

    Raises:
        StandardizeError: clang-format 归一化失败。
    """
    if not _is_header(path):
        return text
    text, stats = order_header_sections(text)
    header_stats["order_header_sections"] = stats
    # 重排移动了成员，重新跑一次 clang-format 把缩进/空行归一化。
    text = format_text(cfg, path, text)
    text, stats = align_comments(text)
    header_stats["align_comments"] = stats
    return text


def finalize_header_steps(cfg, files):
    """外部命令扩展执行后，重新应用头文件内部步骤。

    ``--apply`` 会先写回暂存结果，再执行外部命令扩展；外部命令可能再次改动
    头文件，使布局重排/注释对齐失效。开启 ``header_steps`` 时这里对本次发现
    的头文件重跑内部步骤，保证布局重排与注释对齐是最后生效的改动；默认关闭
    时直接返回 0，不读取也不改写任何头文件。仅在配置了外部命令扩展且
    ``format``/``header_steps`` 开启时由调用方触发。

    Args:
        cfg (dict): 完整配置。
        files (list[str]): 本次处理的源文件绝对路径。

    Returns:
        int: 被重新改写的头文件数量。

    Raises:
        StandardizeError: 读取或重新格式化头文件失败。
    """
    if not header_steps_enabled(cfg):
        return 0
    rewritten = 0
    for path in files:
        if not _is_header(path) or not os.path.isfile(path):
            continue
        try:
            original = _read_bytes(path)
            text = _decode(original, path)
            updated = _apply_header_steps(cfg, path, text, {})
            if updated != text:
                with open(path, "wb") as stream:
                    stream.write(updated.encode("utf-8"))
                rewritten += 1
        except OSError as exc:
            raise StandardizeError(
                "cannot finalize header steps for {0}: {1}".format(path, exc))
    return rewritten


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


def _apply_plain_pipeline(cfg, path, text, header_stats):
    """执行 format + 头文件内部步骤（不含 tidy）。

    供 ``tidy_apply = false`` 时重算可应用文本，与正常流水线中 format 之后
    的部分完全一致；头文件内部步骤同样受 ``header_steps`` 开关控制。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        text (str): 起始文本（原始内容）。
        header_stats (dict): 收集内部步骤统计的字典。

    Returns:
        str: format + 头文件内部步骤处理后的文本。

    Raises:
        StandardizeError: clang-format 或内部步骤执行失败。
    """
    current = text
    if cfg.get("format", False):
        current = format_text(cfg, path, current)
    if header_steps_enabled(cfg):
        current = _apply_header_steps(cfg, path, current, header_stats)
    return current


def process_file(cfg, path, relative_path, compile_dir):
    """处理一个文件并返回结果字典。

    流水线顺序：clang-tidy -> clang-format -> [开启时] order_header_sections
    -> clang-format 归一化 -> align_comments。两个头文件内部步骤只处理
    ``.h``/``.hpp``，且只在 ``header_steps = true`` 与 ``format = true`` 同时
    成立时执行（默认关闭），是流水线的最后两步；外部命令扩展由 CLI 在暂存
    之后执行。

    tidy 只读取导出 fix 并在内存中应用，clang-format 从 stdin 读取；整个
    过程不写源文件，最终结果只写入暂存区。未执行 --apply 时源码不会改变，
    也不会顺带修改被 include 的第三方或 Qt 头文件。

    ``tidy_apply = false`` 时 tidy 的修复只进入 diff/报告，不进入可应用暂存：
    这里会额外计算一份"跳过 tidy"的 format + 内部步骤结果作为暂存内容，并在
    结果里分别给出报告的 result 与可应用的 apply_result。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        relative_path (str): 相对项目根目录的路径。
        compile_dir (str | None): compile_commands.json 所在目录。

    Returns:
        dict: 含 path、ok、changed（diff/报告是否变化）、apply_changed
        （是否有可应用变化）、original/result（报告文本）、entry（可应用
        暂存的 meta 记录，可能为 None）、stages（各阶段归因）、header_steps
        （内部步骤统计）。

    Raises:
        StandardizeError: 源文件不是 UTF-8。
    """
    original_bytes = _read_bytes(path)
    original_text = _decode(original_bytes, path)
    original_hash = staging.sha256_hex(original_bytes)
    mode = os.stat(path).st_mode
    current_text = original_text
    header_stats = {}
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

        if header_steps_enabled(cfg):
            before_steps = current_text
            try:
                current_text = _apply_header_steps(
                    cfg, path, current_text, header_stats)
            except StandardizeError as exc:
                return _failed(relative_path, exc)
            except Exception as exc:
                return _failed(relative_path, exc)
            stages["header_steps"] = _stage_record(
                before_steps, current_text, applied=True)

    reported_text = current_text
    changed = reported_text != original_text

    apply_text = reported_text
    if use_tidy and not tidy_apply:
        # tidy 不进入可应用暂存：从原始内容重新执行 format + 内部步骤。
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
        "header_steps": header_stats,
    }
