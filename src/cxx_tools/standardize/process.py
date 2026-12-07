# -*- coding: utf-8 -*-
"""单个源文件的 clang-tidy/clang-format 与头文件内部步骤处理。"""

import os
import re

from ..common.errors import ToolError
from ..common.process import run_command
from ..common.tools import resolve_tool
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
    ABI）。``format = false`` 时无论开关如何都跳过。

    Args:
        cfg (dict): 完整配置。

    Returns:
        bool: 是否执行 ``order_header_sections`` 与 ``align_comments``。
    """
    return (bool(cfg.get("header_steps", False)) and
            bool(cfg.get("format", False)))


def _read_bytes(path):
    """读取文件字节。

    只读文件内容，不解释字符集；解码由 :func:`_decode` 负责。tidy 的
    fixit 应用路径直接使用 ``Path.read_bytes()``，不在这里再绕一层。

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

    领域异常（standardize/pkg/audit/ci 的公共基类 :class:`ToolError`）的文案
    已经自带文件/命令上下文，直接透传；其它异常来自并行 worker 里未被预期的
    ``except Exception``（例如内部步骤的编程错误），报告里额外带上异常类型，
    否则只有一句 "list index out of range" 无法定位是哪一类问题。

    Args:
        relative_path (str): 相对项目根目录的路径。
        error (Exception | str): 失败原因。

    Returns:
        dict: 处理结果字典。
    """
    if isinstance(error, (ToolError, str)):
        message = str(error)
    else:
        message = "{0}: {1}".format(type(error).__name__, error)
    return {
        "path": relative_path,
        "ok": False,
        "changed": False,
        "error": message,
    }


def _is_header(path):
    """判断路径是否是内部步骤处理的目标头文件。

    Args:
        path (str): 源文件绝对路径。

    Returns:
        bool: 后缀为 ``.h``/``.hpp`` 时返回 True。
    """
    return path.lower().endswith(HEADER_SUFFIXES)


def _parse_comment_settings(text):
    """从 clang-format 配置文件/``--dump-config`` 输出解析两个设置。

    Args:
        text (str): YAML 文本。

    Returns:
        tuple[int | None, bool | None]: ``(ColumnLimit, AlignTrailingComments)``；
        配置里没有对应键时返回 None（由调用方决定默认值）。
    """
    limit = None
    aligns = None
    match = re.search(r"^\s*ColumnLimit\s*:\s*(\d+)", text, re.M)
    if match:
        limit = int(match.group(1))
    # AlignTrailingComments 的写法随 clang-format 版本变化：旧版本是单行
    # 标量（``AlignTrailingComments: true``），中间版本是嵌套的
    # ``Enabled: true``，clang-format 21 起是嵌套的 ``Kind: Always/Never``。
    # 三种写法都要能解析，否则 --dump-config 会静默回退成默认值。
    #
    # clang-format 22/23 的嵌套块里 ``Kind`` 不是第一行（前面还有
    # ``AlignPPAndNotPP``），所以不能在块首就要求 ``Enabled|Kind``：
    # 先取出整个缩进块，再在块内查找这两类键。
    match = re.search(
        r"^\s*AlignTrailingComments\s*:\s*(true|false)\b",
        text, re.M | re.I)
    if match:
        aligns = match.group(1).lower() == "true"
    else:
        block = re.search(
            r"^[ \t]*AlignTrailingComments[ \t]*:[ \t]*\r?\n"
            r"((?:[ \t]+\S[^\n]*\r?\n?)*)",
            text, re.M | re.I)
        if block:
            for line in block.group(1).splitlines():
                nested = re.match(
                    r"[ \t]+(?:Enabled|Kind)[ \t]*:[ \t]*(\w+)",
                    line, re.I)
                if nested:
                    aligns = nested.group(1).lower() in ("true", "always")
                    break
    return limit, aligns


def _dump_config_settings(cfg):
    """用 ``clang-format --dump-config`` 读取实际生效的注释设置。

    未显式配置 ``clang_format_config`` 时，clang-format 按项目根/源文件位置
    查找 ``.clang-format``；只读某个猜测路径会漏掉 BasedOnStyle 的默认值。
    dump-config 给出的是解析、继承之后真正生效的配置（含默认值）。

    Args:
        cfg (dict): 完整配置。

    Returns:
        tuple[int, bool] | None: 工具不可用/执行失败/输出无法解析时返回 None，
        由调用方降级（先读根 ``.clang-format``，再退回默认值）。
    """
    root = cfg.get("root") or os.getcwd()
    executable = resolve_tool(cfg.get("clang_format", "clang-format"))
    if executable is None:
        return None
    # 不按"项目根是否存在 .clang-format"早退：配置文件可以在项目根之上
    # （monorepo 常见布局），clang-format 自己会从 --assume-filename 所在
    # 目录逐级向上查找。以它的实际生效配置为准，才能保证
    # AlignTrailingComments/ColumnLimit 与 formatter 看到的一致。
    probe = os.path.join(root, "__cxx_standardize_probe.cpp")
    try:
        # --dump-config 不读 stdin：显式传空串，避免继承调用方的 stdin
        # （交互式测试/终端下会等待输入）。
        result = run_command(
            [executable, "--assume-filename=" + probe, "--dump-config"],
            root, input_text="")
    except OSError:
        # 工具存在但无法执行（权限/中断等）：降级到读根配置，再退默认值。
        return None
    if result.returncode != 0:
        return None
    limit, aligns = _parse_comment_settings(result.stdout)
    if limit is None and aligns is None:
        return None
    # clang-format 默认对齐行尾注释（dump-config 通常会给出显式值）。
    return (0 if limit is None else limit,
            True if aligns is None else aligns)


def _root_format_config_settings(cfg):
    """读取项目根 ``.clang-format`` 的注释设置（dump-config 不可用时的退路）。

    只作为 :func:`_dump_config_settings` 的降级路径：不能替代 dump-config，
    因为它不会向上级目录查找（配置在 monorepo 上层时读不到）。仅在
    clang-format 不可执行/执行失败/输出无法解析时使用。

    Args:
        cfg (dict): 完整配置。

    Returns:
        tuple[int, bool] | None: 根目录没有配置文件时返回 None。
    """
    root = cfg.get("root") or os.getcwd()
    for name in (".clang-format", "_clang-format"):
        path = os.path.join(root, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as stream:
                limit, aligns = _parse_comment_settings(stream.read())
        except OSError:
            continue
        # 文件里没写 ColumnLimit 时真实值取决于 BasedOnStyle，保守按"不限宽"
        # 处理；AlignTrailingComments 的 clang-format 默认值是 true。
        return (0 if limit is None else limit,
                True if aligns is None else aligns)
    return None


def header_comment_settings(cfg):
    """读取注释对齐需要的两个配置，并缓存到 cfg 里。

    ``align_comments`` 必须知道 clang-format 的列宽上限，才能保证产出的行不超
    列宽；同时成员行尾注释只能有一个拥有者——formatter 开启
    ``AlignTrailingComments`` 时交给它，否则才由对齐步骤负责。

    显式配置 ``clang_format_config`` 时沿用该文件；未显式配置时按 clang-format
    的真实查找规则读项目根（及上溯）``.clang-format`` 的实际生效配置，不能
    只看显式配置——否则项目根 ``.clang-format`` 的 ``AlignTrailingComments``/
    ``ColumnLimit`` 会被忽略，两个对齐器同时生效。

    Args:
        cfg (dict): 完整配置；缓存写回 ``cfg["_header_comment_settings"]``。

    Returns:
        tuple[int, bool]: ``(列宽上限（字节，0 表示不限制）, formatter 是否
        负责行尾注释对齐)``。
    """
    cached = cfg.get("_header_comment_settings")
    if cached is not None:
        return cached
    limit = 0
    fmt_aligns = False
    config_path = cfg.get("clang_format_config")
    if config_path:
        try:
            with open(config_path, encoding="utf-8", errors="ignore") as stream:
                text = stream.read()
            limit, fmt_aligns = _parse_comment_settings(text)
            if limit is None:
                limit = 0
            if fmt_aligns is None:
                # clang-format 的默认值就是 true。
                fmt_aligns = True
        except OSError:
            limit, fmt_aligns = 0, False
    else:
        settings = _dump_config_settings(cfg)
        if settings is None:
            settings = _root_format_config_settings(cfg)
        if settings is not None:
            limit, fmt_aligns = settings
    cfg["_header_comment_settings"] = (limit, fmt_aligns)
    return limit, fmt_aligns


def _apply_header_steps(cfg, path, text, header_stats):
    """执行头文件内部步骤（clang-format 之后、流水线末尾）。

    只处理 ``.h``/``.hpp``：``order_header_sections`` 重排类成员区后重新跑
    一次 clang-format 归一化，再由 ``align_comments`` 对齐注释。对齐受
    ``ColumnLimit`` 约束，且成员行尾注释只由一方负责（见
    :func:`header_comment_settings`），因此单趟即可得到不动点。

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
    limit, fmt_aligns = header_comment_settings(cfg)
    text, stats = align_comments(
        text, column_limit=limit, align_members=not fmt_aligns)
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
                staging.write_file_atomic(
                    path, updated.encode("utf-8"),
                    os.stat(path).st_mode)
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


def process_file(cfg, path, relative_path, compile_dir, tidy_text=None):
    """处理一个文件并返回结果字典。

    流水线顺序：clang-tidy -> clang-format -> [开启时] order_header_sections
    -> clang-format 归一化 -> align_comments。两个头文件内部步骤只处理
    ``.h``/``.hpp``，且只在 ``header_steps = true`` 与 ``format = true`` 同时
    成立时执行（默认关闭），是流水线的最后两步；外部命令扩展由 CLI 在暂存
    之后执行。

    tidy 用 clang 官方工具把导出 fix 应用到临时副本，clang-format 从 stdin
    读取；整个过程不写源文件，最终结果只写入暂存区。未执行 --apply 时源码不会
    改变，也不会顺带修改被 include 的第三方或 Qt 头文件。

    ``tidy_text`` 是 CLI 全局合并阶段算好的 tidy 结果（可能包含其它 TU 带来
    的跨文件修复）；为 None 时退回单文件 :func:`tidy_fixit.tidy_file`（只
    应用单文件内的修复，跨文件诊断组整组丢弃）。标准流水线始终传入合并结果，
    保证跨文件命名修复两边一起落地。

    ``tidy_apply = false`` 时 tidy 的修复只进入 diff/报告，不进入可应用暂存：
    这里会额外计算一份"跳过 tidy"的 format + 内部步骤结果作为暂存内容，并在
    结果里分别给出报告的 result 与可应用的 apply_result。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        relative_path (str): 相对项目根目录的路径。
        compile_dir (str | None): compile_commands.json 所在目录。
        tidy_text (bytes | None): 全局合并后的 tidy 结果；None 表示按单文件
            路径处理。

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
            if tidy_text is None:
                tidy_bytes = tidy_file(cfg, path, compile_dir)
            else:
                tidy_bytes = tidy_text
            current_text = _decode(tidy_bytes, path)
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
            except Exception as exc:
                # 单个文件的步骤失败（含内部步骤的编程错误）收敛成该文件
                # 的失败结果，不能带崩整批处理。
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
