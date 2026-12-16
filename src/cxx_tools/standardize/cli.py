# -*- coding: utf-8 -*-
"""standardize 命令行入口和流水线调度。"""

import argparse
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from cxx_tools.common.cli import (add_config_argument, add_version_argument,
                                  run_main)
from cxx_tools.common.paths import resolve
from cxx_tools.common.process import run_script
from cxx_tools.common.tools import resolve_tool

from . import diff, discover, lock, pathkey, rename, staging, tidy_fixit
from .compile_db.validate import (prepare_compile_commands,
                                  prepare_tidy_compile_commands)
from .config import load_config, resolve_clang_tidy
from .formatting import validate_style
from .. import __version__
from ..common.errors import ConfigError
from .errors import StandardizeError
from .process import finalize_header_steps, header_steps_enabled, process_file
from ..common.compile_db.tidy import framework_header_advice


def _load(args, require_paths=None):
    """读取配置并应用本次运行的路径列表覆盖。

    除位置参数 ``paths`` 外，所有行为参数都来自 ``standardize.toml``；
    ``--apply`` 不接受位置路径。路径类配置由配置加载阶段相对 ``root`` 解析。

    Args:
        args (argparse.Namespace): 已解析的命令行参数。
        require_paths (bool | None): 是否要求配置路径存在；None 表示按
            ``--apply`` 推导（应用暂存区不需要重新扫描源码，改名模式则需
            要）。

    Returns:
        dict: 完整 standardize 配置。

    Raises:
        ConfigError: 配置文件、字段或路径非法。
        StandardizeError: 根目录或命令行覆盖路径非法。
    """
    config_path = args.config
    explicit = config_path is not None
    if config_path is None:
        config_path = os.path.join(os.getcwd(), "standardize.toml")
    else:
        config_path = os.path.abspath(config_path)
    if require_paths is None:
        require_paths = not args.apply
    if explicit or os.path.isfile(config_path):
        cfg = load_config(config_path, require_paths)
    else:
        cfg = load_config(None, require_paths)

    root = cfg["root"]
    if args.paths:
        paths = []
        for item in args.paths:
            absolute = resolve(root, item)
            if not os.path.exists(absolute):
                raise StandardizeError("path does not exist: {0}".format(absolute))
            paths.append(absolute)
        cfg["paths"] = paths
    return cfg


def _rule_configured(cfg, config_key, root_name):
    """返回项目是否配置了某个 clang 工具的规则文件。

    只判断配置来源是否存在，不判断工具可执行文件是否可用：``--apply``
    不需要工具，但必须用与 ``run`` 相同的"能否处理源码"口径。clang-format
    与 clang-tidy 的判定只差配置键和默认文件名，实现共用这一份。

    Args:
        cfg (dict): 完整配置。
        config_key (str): 显式规则文件路径的配置键。
        root_name (str): 项目根下的默认规则文件名（如 ``.clang-format``）。

    Returns:
        bool: 显式配置了 ``config_key``，或项目根存在 ``root_name`` 时返回
        True。
    """
    return bool(cfg.get(config_key)) or os.path.isfile(
        os.path.join(cfg["root"], root_name))


def _format_effective(cfg):
    """返回 format 是否真的可用（配置 + 配置文件 + 命令）。

    ``apply`` 不走 ``_configure_tools``，但 finalize 头文件仍需要与 run 相同
    的可用性判断；否则缺少 .clang-format 时会退回 clang-format 默认风格。
    """
    if not cfg.get("format"):
        return False
    return (_rule_configured(cfg, "clang_format_config", ".clang-format")
            and resolve_tool(cfg["clang_format"]) is not None)


def _has_processing(cfg):
    """返回本次配置是否会扫描/处理源码。

    与 :func:`_configure_tools` 关闭缺失配置文件后的结果保持一致：头文件内部
    步骤要求 ``header_steps = true`` 且 ``format = true``，因此跟随 ``format``
    开关，不单独触发源码扫描；只配了外部命令扩展时不需要发现源文件。

    ``apply`` 不经过 ``_configure_tools``，但必须用同一判定：否则"只配置了
    外部命令扩展、项目根没有 .clang-format/.clang-tidy"的配置在 ``run`` 里
    不会产生暂存区，``--apply`` 却按"应该有暂存区"报 no staged result。

    Args:
        cfg (dict): 完整配置。

    Returns:
        bool: 需要发现并处理源文件时返回 True。
    """
    format_configured = _rule_configured(
        cfg, "clang_format_config", ".clang-format")
    tidy_configured = _rule_configured(
        cfg, "clang_tidy_config", ".clang-tidy")
    return ((cfg["format"] and format_configured)
            or (cfg["tidy"] and tidy_configured))


def _configure_tools(cfg):
    """检查有效工具和配置文件。

    Args:
        cfg (dict): 完整配置（只读；不会就地修改调用方的 dict）。

    Returns:
        dict: 按工具可用性调整过 ``format``/``tidy`` 的新配置。

    Raises:
        StandardizeError: format/tidy 都关闭且没有命令扩展、缺少对应的项目
            配置，或工具不可用。
    """
    cfg = dict(cfg)
    has_commands = bool(cfg.get("extensions"))
    if not cfg["format"] and not cfg["tidy"] and not has_commands:
        raise StandardizeError("format and tidy are both disabled; nothing to do")
    # 显式配置了 clang_format_config / clang_tidy_config 时不要求项目根
    # 有默认文件（配置加载阶段已校验显式文件存在）。
    has_format = _rule_configured(cfg, "clang_format_config", ".clang-format")
    has_tidy = _rule_configured(cfg, "clang_tidy_config", ".clang-tidy")
    if cfg["format"] and not has_format:
        print("[cxx-standardize] warning: .clang-format not found; format disabled")
        cfg["format"] = False
    if cfg["tidy"] and not has_tidy:
        print("[cxx-standardize] warning: .clang-tidy not found; tidy disabled")
        cfg["tidy"] = False
    if not cfg["format"] and not cfg["tidy"] and not has_commands:
        raise StandardizeError(
            "no .clang-format or .clang-tidy found at project root")
    if cfg["format"] and resolve_tool(cfg["clang_format"]) is None:
        raise StandardizeError(
            "clang-format not found: {0}".format(cfg["clang_format"]))
    if cfg["format"]:
        validate_style(
            cfg, os.path.join(cfg["root"], ".cxx_standardize_style_probe.cpp"))
    if cfg["tidy"]:
        # 候选列表在这里统一解析并写入 cfg，后续 tidy_fixit 直接复用，
        # 不逐文件探测；全部候选缺失时错误信息列出已试候选。
        cfg["clang_tidy_path"] = resolve_clang_tidy(cfg)
        candidates = cfg["clang_tidy_candidates"]
        if len(candidates) > 1:
            print("[cxx-standardize] clang-tidy: using {0} (candidates: {1})"
                  .format(cfg["clang_tidy_path"], ", ".join(candidates)))
    return cfg

def _run_command_extensions(cfg, mode, cwd=None):
    """按配置顺序执行外部命令扩展。

    Args:
        cfg (dict): 完整配置。
        mode (str): ``check`` 或 ``apply``。
        cwd (str | None): 执行目录；None 表示项目根目录。

    Returns:
        int: 0 全部成功；1 check 发现差异；2 有命令执行失败。
    """
    commands = cfg.get("extensions", [])
    if not commands:
        return 0
    workdir = cwd or cfg["root"]
    status = 0
    for spec in commands:
        command = spec[mode]
        print("[cxx-standardize] extension {0} {1}: {2}".format(
            spec["name"], mode, " ".join(command)))
        returncode, stdout, stderr = run_script(
            command, workdir, spec["timeout_sec"])
        if stdout:
            print(stdout.rstrip("\n"))
        if stderr:
            sys.stderr.write(stderr.rstrip("\n") + "\n")
        if returncode == 0:
            continue
        print("[cxx-standardize] extension {0} {1} failed with exit code {2}"
              .format(spec["name"], mode, returncode))
        if mode == "apply" or returncode != 1:
            status = 2
            if mode == "apply":
                return status
        elif status == 0:
            status = 1
    return status


def _run_check_extensions(cfg, staged_entries):
    """执行外部扩展的 check；有暂存结果时在临时项目视图中执行。

    Args:
        cfg (dict): 完整配置。
        staged_entries (list[dict]): 已暂存文件记录。

    Returns:
        int: 0 全部成功；1 有差异；2 执行失败。
    """
    if not cfg.get("extensions"):
        return 0
    if not staged_entries:
        return _run_command_extensions(cfg, "check")
    temp_dir, view_root = staging.materialize_check_view(
        cfg, staged_entries)
    try:
        return _run_command_extensions(cfg, "check", view_root)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _print_tidy_failure_advice(cfg, failed):
    """tidy 失败时解析错误输出，必要时输出定向建议。

    Args:
        cfg (dict): 完整配置。
        failed (list[dict]): 处理失败的文件（含 ``path``、``error``）。
    """
    if not cfg.get("tidy") or not failed:
        return
    output = "\n".join(str(item.get("error", "")) for item in failed)
    # 单次运行的输出只需一条 error 就值得提示（audit 的门槛更严）。
    advice = framework_header_advice([output], cfg["root"],
                                     min_errors=1)
    if advice:
        print("[cxx-standardize] hint: {0}".format(advice))


def _print_summary(cfg, files, results):
    """输出处理统计。

    Args:
        cfg (dict): 完整配置。
        files (list[str]): 发现的文件列表。
        results (list[dict]): 每个文件的处理结果。
    """
    changed = 0
    failed = 0
    for result in results:
        if not result["ok"]:
            failed += 1
        elif result["changed"]:
            changed += 1
    print("[cxx-standardize] processed: {0}".format(len(files)))
    print("[cxx-standardize] changed: {0}".format(changed))
    print("[cxx-standardize] unchanged: {0}".format(len(files) - changed - failed))
    print("[cxx-standardize] failed: {0}".format(failed))
    step_totals = {}
    for result in results:
        for name, stats in result.get("header_steps", {}).items():
            total = step_totals.setdefault(name, {})
            for key, value in stats.items():
                total[key] = total.get(key, 0) + value
    for name in sorted(step_totals):
        fields = ", ".join(
            "{0}={1}".format(key, step_totals[name][key])
            for key in sorted(step_totals[name]))
        print("[cxx-standardize] header step {0}: {1}".format(name, fields))
    applicable = 0
    report_only = 0
    for result in results:
        if result["ok"] and result["changed"]:
            if result.get("apply_changed"):
                applicable += 1
            else:
                report_only += 1
    if report_only:
        print("[cxx-standardize] report-only: {0} (tidy_apply = false; not "
              "included in the applicable stage)".format(report_only))
    if changed:
        print("[cxx-standardize] diff: {0}".format(cfg["diff"]))
    if applicable:
        print("[cxx-standardize] apply with: cxx-standardize --apply")
    elif changed:
        print("[cxx-standardize] no applicable changes (report-only run)")
    for result in results:
        if not result["ok"]:
            print("[cxx-standardize] FAILED {0}: {1}".format(
                result["path"], result["error"]))


def _real_key(path):
    """返回文件的比较键（文件身份优先，取不到 inode 时退回路径键）。

    大小写不敏感文件系统（Windows/macOS）上同一文件的不同拼写必须得到同一
    个键，否则 tidy 导出结果、跨文件合并目标与"已处理文件"集合会对不上，
    同一文件被处理/暂存两次。键由 :func:`pathkey.file_key` 统一计算，与
    ``tidy_fixit.merge_exports`` 的 changes 键保持一致。

    Args:
        path (str): 文件路径。

    Returns:
        tuple: 可哈希的去重键（``("inode", dev, ino)`` 或 ``("path", ...)``）。
    """
    return pathkey.file_key(path)


def _export_tidy_fixes(cfg, files, compile_dir, workers):
    """并行导出每个文件的 tidy fix（只读，不写任何源码）。

    Args:
        cfg (dict): 完整配置。
        files (list[str]): 待处理文件绝对路径。
        compile_dir (str | None): compile_commands.json 所在目录。
        workers (int): 并行度。

    Returns:
        tuple[dict[str, list[str]], dict[str, str]]: ``(realpath 键 -> fix
        YAML 文本列表, 相对路径 -> 失败原因)``。
    """
    exports = {}
    failures = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for path in files:
            future = pool.submit(
                tidy_fixit.export_fix_yaml, cfg, path, compile_dir)
            futures[future] = path
        for future in as_completed(futures):
            path = futures[future]
            relative = os.path.relpath(path, cfg["root"])
            try:
                exports[_real_key(path)] = future.result()
            except Exception as exc:
                if isinstance(exc, StandardizeError):
                    failures[relative] = str(exc)
                else:
                    failures[relative] = "{0}: {1}".format(
                        type(exc).__name__, exc)
    return exports, failures


def _tidy_texts_for_files(cfg, files, merged):
    """返回每个处理文件的 tidy 结果字节（未命中时读原文）。

    Args:
        cfg (dict): 完整配置。
        files (list[str]): 待处理文件绝对路径。
        merged (dict): :func:`tidy_fixit.merge_exports` 的结果。

    Returns:
        dict[str, bytes]: realpath 键到 tidy 结果字节。
    """
    changes = merged["changes"]
    texts = {}
    for path in files:
        change = changes.get(_real_key(path))
        if change is not None:
            texts[_real_key(path)] = change["updated"]
            continue
        with open(path, "rb") as stream:
            texts[_real_key(path)] = stream.read()
    return texts


def _print_tidy_merge_summary(cfg, files, merged):
    """输出跨文件 tidy 合并的告警与"改到 paths 之外"的提示。

    Args:
        cfg (dict): 完整配置。
        files (list[str]): 本次处理的文件绝对路径。
        merged (dict): :func:`tidy_fixit.merge_exports` 的结果。
    """
    if merged["skipped_groups"]:
        print("[cxx-standardize] warning: skipped {0} tidy fix group(s) "
              "whose replacements touch files outside the project, "
              "build/stage/excluded directories, or missing files; fixes "
              "are applied as a whole diagnostic group, never half-applied"
              .format(merged["skipped_groups"]))
        for item in merged.get("skipped_targets")[:5]:
            print("[cxx-standardize]   skipped target: {0}".format(item))
    processed = {_real_key(path) for path in files}
    outside = [change for key, change in sorted(merged["changes"].items())
               if key not in processed]
    if outside:
        print("[cxx-standardize] tidy cross-file: {0} file(s) outside the "
              "processed paths changed by merged fixes".format(len(outside)))
        for change in outside[:20]:
            print("[cxx-standardize]   cross-file: {0}".format(
                os.path.relpath(change["path"], cfg["root"])))


def _cross_file_entries(cfg, files, merged, tidy_apply):
    """把跨文件 tidy 修复里"不在处理集合内"的文件转成 diff/暂存记录。

    Args:
        cfg (dict): 完整配置。
        files (list[str]): 本次处理的文件绝对路径。
        merged (dict): :func:`tidy_fixit.merge_exports` 的结果。
        tidy_apply (bool): tidy 结果是否进入可应用暂存。

    Returns:
        tuple[list[dict], list[dict], list[dict]]: ``(diff 记录, 暂存记录,
        只报告记录)``。
    """
    processed = {_real_key(path) for path in files}
    changed = []
    entries = []
    report_only = []
    for key, change in sorted(merged["changes"].items()):
        if key in processed:
            continue
        relative = os.path.relpath(change["path"], cfg["root"])
        before = staging.sha256_hex(change["original"])
        after = staging.sha256_hex(change["updated"])
        changed.append({
            "path": relative,
            "original": change["original"].decode("utf-8", "replace"),
            "result": change["updated"].decode("utf-8", "replace"),
        })
        stage = {"tidy": {"changed": True, "before_sha256": before,
                          "after_sha256": after,
                          "applied": bool(tidy_apply)}}
        if tidy_apply:
            entry = staging.save_result(
                cfg, relative, change["updated"], before, change["mode"])
            entry["stages"] = stage
            entry["applied"] = True
            entries.append(entry)
        else:
            report_only.append({
                "path": relative,
                "original_sha256": before,
                "reported_sha256": after,
                "stages": stage,
            })
    return changed, entries, report_only


def run(cfg, check=False):
    """发现、并行处理内部步骤、执行外部命令扩展并汇总。

    先获取项目级运行锁：两个实例同时处理同一项目会互相清空/覆盖暂存区与
    diff，留下 ``meta.json`` 与暂存内容对不上的混合暂存区（R3S-4）。
    ``--check`` 也走这里加锁：它虽然不写源码，但会清空并重写暂存区与 diff，
    必须与写盘实例互斥。

    Args:
        cfg (dict): 完整配置。
        check (bool): 为 True 时存在改动或扩展检查失败即返回 1。

    Returns:
        int: 0 无改动且全部成功；1 发现改动或扩展检查失败；2 有文件
        处理失败或扩展脚本执行错误。

    Raises:
        StandardizeError: 另一个 standardize 实例正持有该项目锁。
    """
    with lock.project_lock(cfg):
        return _run_locked(cfg, check)


def _run_locked(cfg, check):
    """在项目锁内执行 :func:`run` 的主体。

    Args:
        cfg (dict): 完整配置。
        check (bool): 同 :func:`run`。

    Returns:
        int: 同 :func:`run`。
    """
    cfg = _configure_tools(cfg)
    staging.clear_stage(cfg)
    files = []
    processing_changed = False
    staged_entries = []

    if _has_processing(cfg):
        files = discover.discover_files(cfg)
        if not files:
            print("[cxx-standardize] no source files found")
            # 清掉上一次运行留下的 diff：否则读者会把旧改动当成这一次的结果。
            diff.write_diff(cfg["diff"], [])
            # 写空 meta：本次运行确实没有待处理文件，后续 --apply 应按
            # "无改动"退出 0；否则同一配置下 --check 退出 0、--apply 却报
            # "no staged result" 退出 2，语义不一致。
            staging.write_meta(cfg, [], [])
        else:
            compile_dir = None
            if cfg["tidy"]:
                compile_dir = prepare_tidy_compile_commands(
                    prepare_compile_commands(cfg, files))

            workers = cfg["jobs"]
            tidy_apply = bool(cfg.get("tidy_apply", True))
            tidy_texts = {}
            tidy_failures = {}
            merged = None
            if cfg["tidy"]:
                # 阶段 1：只读导出所有 TU 的 fix；阶段 2：全局合并（跨文件
                # 诊断组整组应用/整组丢弃）。tidy 只在这里跑一次，后续
                # 处理阶段直接使用合并结果，不重复调用 clang-tidy。
                exports, tidy_failures = _export_tidy_fixes(
                    cfg, files, compile_dir, workers)
                export_list = [
                    {"path": path,
                     "yamls": exports.get(_real_key(path)) or []}
                    for path in files]
                try:
                    merged = tidy_fixit.merge_exports(
                        cfg, export_list, compile_dir)
                except StandardizeError as exc:
                    print("[cxx-standardize] error: {0}".format(exc))
                    return 2
                tidy_texts = _tidy_texts_for_files(cfg, files, merged)
                _print_tidy_merge_summary(cfg, files, merged)
            results = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {}
                for path in files:
                    relative = os.path.relpath(path, cfg["root"])
                    if relative in tidy_failures:
                        results.append({
                            "path": relative,
                            "ok": False,
                            "changed": False,
                            "error": tidy_failures[relative],
                        })
                        continue
                    future = pool.submit(
                        process_file, cfg, path, relative, compile_dir,
                        tidy_texts.get(_real_key(path)))
                    futures[future] = relative
                for future in as_completed(futures):
                    try:
                        results.append(future.result())
                    except Exception as exc:
                        # 单个 worker 里未被 process_file 收敛的异常（编程
                        # 错误或环境问题）不能带崩整批处理；但只留消息会丢失
                        # 异常类型，报告里补上类型名便于定位。
                        results.append({
                            "path": futures[future],
                            "ok": False,
                            "changed": False,
                            "error": "{0}: {1}".format(
                                type(exc).__name__, exc),
                        })
            results.sort(key=lambda item: item["path"])

            changed_entries = [
                {"path": result["path"],
                 "original": result["original"],
                 "result": result["result"]}
                for result in results
                if result["ok"] and result["changed"]
            ]
            failed = [
                {"path": result["path"], "error": result["error"]}
                for result in results if not result["ok"]
            ]
            staged_entries = [
                result["entry"] for result in results
                if result["ok"] and result.get("apply_changed")]
            report_only = [
                {"path": result["path"],
                 "original_sha256": result["original_sha256"],
                 "reported_sha256": staging.sha256_hex(
                     result["result"].encode("utf-8")),
                 "stages": result["stages"]}
                for result in results
                if result["ok"] and result["changed"]
                and not result.get("apply_changed")]
            if merged is not None:
                extra_changed, extra_entries, extra_report_only = (
                    _cross_file_entries(cfg, files, merged, tidy_apply))
                changed_entries.extend(extra_changed)
                staged_entries.extend(extra_entries)
                report_only.extend(extra_report_only)
            diff.write_diff(cfg["diff"], changed_entries)
            staging.write_meta(cfg, staged_entries, failed, report_only)
            _print_summary(cfg, files, results)
            if failed:
                _print_tidy_failure_advice(cfg, failed)
                return 2
            processing_changed = bool(changed_entries)

    command_returncode = _run_check_extensions(cfg, staged_entries)
    if command_returncode == 2:
        return 2
    if command_returncode == 1:
        # 1 视为"有差异/检查失败"；普通模式只提示用 --apply。
        if not check:
            print("[cxx-standardize] extension check reported differences; "
                  "use --apply to run the apply command")
            return 0
        return 1
    if check and processing_changed:
        return 1
    return 0


def apply(cfg, keep_stage):
    """应用暂存结果。

    先获取项目级运行锁（与 :func:`run` 同一把）：读暂存区、写回源码、最后
    清空暂存区必须与另一个实例互斥，否则可能把对方的半成品暂存内容应用到
    源码。

    Args:
        cfg (dict): 完整配置。
        keep_stage (bool): 为 True 时应用后保留暂存区。

    Returns:
        int: 0 成功；2 外部命令扩展的 apply 命令失败（此时保留暂存区）。

    Raises:
        StandardizeError: 暂存区缺失、冲突、写回失败，或另一个实例正持有
            项目锁。
    """
    with lock.project_lock(cfg):
        return _apply_locked(cfg, keep_stage)


def _apply_locked(cfg, keep_stage):
    """在项目锁内执行 :func:`apply` 的主体。

    Args:
        cfg (dict): 完整配置。
        keep_stage (bool): 为 True 时应用后保留暂存区。

    Returns:
        int: 0 成功；2 外部命令扩展的 apply 命令失败（暂存区保留）。
    """
    # --apply 的契约是“应用暂存区”，与本次运行的 format/tidy 开关无关：
    # 暂存区可能是上一次运行留下的，关闭处理开关不代表丢弃它。只有纯外部
    # 命令扩展、且从未产生暂存区的场景才允许 without-stage apply。
    meta = staging.read_meta(cfg)
    if meta is None and not _has_processing(cfg):
        applied = 0
        meta = {}
    else:
        applied = staging.apply_stage(cfg)
        meta = meta or {}
    report_only = len(meta.get("report_only") or [])
    print("[cxx-standardize] applied: {0}".format(applied))
    if report_only:
        print("[cxx-standardize] report-only changes not applied: {0} "
              "(tidy_apply = false)".format(report_only))
    command_returncode = _run_command_extensions(cfg, "apply")
    # 外部命令扩展可能再次改动头文件：开启 header_steps 时内部步骤必须在它们
    # 之后重新应用，否则布局重排/注释对齐会被外部命令覆盖。默认关闭或
    # format 实际不可用时不补跑，避免退回 clang-format 默认风格。
    if (command_returncode == 0 and cfg.get("extensions")
            and header_steps_enabled(cfg) and _format_effective(cfg)):
        applied_paths = [
            os.path.join(cfg["root"], entry["path"])
            for entry in (meta.get("files") or [])
            if isinstance(entry, dict) and isinstance(entry.get("path"), str)
        ]
        rewritten = finalize_header_steps(cfg, applied_paths)
        if rewritten:
            print("[cxx-standardize] finalized header steps: {0} "
                  "file(s)".format(rewritten))
    if not keep_stage:
        if command_returncode == 0:
            staging.clear_stage(cfg)
        else:
            print("[cxx-standardize] extension apply failed; stage kept "
                  "for inspection/retry")
    if command_returncode != 0:
        return 2
    return 0


def build_parser():
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器实例。
    """
    parser = argparse.ArgumentParser(
        prog="cxx-standardize",
        description="clang-format/clang-tidy batch standardizer")
    parser.add_argument("paths", nargs="*", help="files or directories to process")
    add_config_argument(parser, None, "standardize.toml", metavar=None)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true",
                        help="apply staged results instead of processing")
    action.add_argument("--check", action="store_true",
                        help="return 1 when changes are found")
    parser.add_argument(
        "--rename", action="store_true",
        help="fix readability-identifier-naming violations from .clang-tidy "
             "(dry run unless --apply is given)")
    parser.add_argument("--keep-stage", action="store_true",
                        help="keep stage directory after apply")
    add_version_argument(parser, "cxx-standardize", __version__)
    return parser


def _run(argv=None):
    """执行一次命令行调用，返回退出码（不含入口层收口）。

    Args:
        argv (list[str] | None): 参数列表；None 表示使用进程参数。

    Returns:
        int: 0 无改动且成功，1 ``--check`` 发现改动（``--rename`` 只读模式
        发现改名同样返回 1），2 配置、工具或用法错误。
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.keep_stage and not args.apply:
        parser.error("--keep-stage requires --apply")
    if args.rename and args.keep_stage:
        parser.error("--keep-stage cannot be used with --rename")
    if args.rename and args.paths:
        parser.error("--rename does not accept paths")
    if args.rename and args.check:
        parser.error("--check cannot be used with --rename; the dry run "
                     "already returns 1 when renames are found")
    if args.apply and args.paths and not args.rename:
        parser.error("--apply does not accept paths")
    try:
        if args.rename:
            cfg = _load(args, require_paths=True)
            # 改名模式同样改源码、写 <stage>/rename-backup 与日志：必须与
            # run/apply 共用同一把项目锁，否则普通 run 的 clear_stage 会删掉
            # 改名正在使用的备份，两边还会交错原子替换同一批源码（H2）。
            with lock.project_lock(cfg):
                return rename.run(cfg, apply_mode=args.apply)
        cfg = _load(args)
        if args.apply:
            return apply(cfg, args.keep_stage)
        return run(cfg, args.check)
    except RecursionError as exc:
        # 目录极深/递归上限不足的兜底（discover 已改为显式栈迭代，这里防
        # 其它递归路径）：不能让 traceback 冒出去，也不能退出 1——1 在
        # --check 下表示"发现差异"，CI 会把崩溃当成正常差异。
        print("[cxx-standardize] error: directory nesting too deep or "
              "recursion limit exceeded: {0}".format(exc), file=sys.stderr)
        return 2
    except (ConfigError, StandardizeError, OSError) as exc:
        # 配置/工具错误和文件系统错误都以统一前缀收尾，不打印 traceback。
        print("[cxx-standardize] error: {0}".format(exc), file=sys.stderr)
        return 2


def main(argv=None):
    """命令行入口，返回进程退出码。

    Windows stdio 与 Ctrl-C → 130 由 :func:`cxx_tools.common.cli.run_main`
    统一收口；``python -m cxx_tools.standardize`` 与安装后的
    ``cxx-standardize`` 都走这个函数。

    Args:
        argv (list[str] | None): 参数列表；None 表示使用进程参数。

    Returns:
        int: 0 无改动且成功，1 ``--check`` 发现改动（``--rename`` 只读模式
        发现改名同样返回 1），2 配置、工具或用法错误，130 用户中断。
    """
    return run_main(_run, argv, "[cxx-standardize]")
