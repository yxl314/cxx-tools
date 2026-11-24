# -*- coding: utf-8 -*-
"""standardize 命令行入口和流水线调度。"""

import argparse
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from cxx_tools.common.cli import (DEFAULT_JOBS, add_config_argument,
                                  add_jobs_argument, add_version_argument,
                                  run_main, validate_jobs)
from cxx_tools.common.paths import resolve
from cxx_tools.common.process import run_script

from . import diff, discover, staging
from .compile_commands import (prepare_compile_commands,
                               prepare_tidy_compile_commands)
from .config import load_config, resolve_clang_tidy
from .formatting import validate_style
from .. import __version__
from ..common.errors import ConfigError
from .errors import StandardizeError
from .process import finalize_header_steps, header_steps_enabled, process_file
from .tidy_fixit import framework_header_advice


def _load(args):
    """读取配置并应用本次运行的命令行覆盖。

    命令行可以覆盖本次运行的处理路径、追加忽略、并行度、处理开关，以及
    产物/暂存路径和工具位置（路径类按 ``--root`` 解析）。项目默认值仍写在
    ``standardize.toml``；``--apply`` 只接受 ``--root``/``--config``/
    ``--stage-dir``/``--keep-stage``，处理类覆盖参数会被拒绝。

    Args:
        args (argparse.Namespace): 已解析的命令行参数。

    Returns:
        dict: 完整 standardize 配置。

    Raises:
        ConfigError: 配置文件、字段或路径非法。
        StandardizeError: 根目录或命令行覆盖路径非法。
    """
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        raise StandardizeError("root is not a directory: {0}".format(root))
    config_path = args.config
    explicit = config_path is not None
    if config_path is None:
        config_path = os.path.join(root, "standardize.toml")
    else:
        config_path = resolve(root, config_path)
    require_paths = not args.apply
    if explicit or os.path.isfile(config_path):
        cfg = load_config(config_path, root, require_paths)
    else:
        cfg = load_config(None, root, require_paths)

    if args.paths:
        paths = []
        for item in args.paths:
            absolute = resolve(root, item)
            if not os.path.exists(absolute):
                raise StandardizeError("path does not exist: {0}".format(absolute))
            paths.append(absolute)
        cfg["paths"] = paths
    if args.exclude:
        cfg["exclude"] = list(cfg["exclude"]) + list(args.exclude)
    if args.jobs is not None:
        cfg["jobs"] = args.jobs
    if args.build_dir:
        cfg["build_dir"] = resolve(root, args.build_dir)
    if args.diff:
        cfg["diff"] = resolve(root, args.diff)
    if args.stage_dir:
        cfg["stage_dir"] = resolve(root, args.stage_dir)
    if args.clang_format:
        cfg["clang_format"] = args.clang_format
    if args.clang_tidy:
        # 命令行覆盖同时替换候选列表，避免配置里的数组在显式指定单个
        # 命令时仍被当作回退候选。
        cfg["clang_tidy_candidates"] = [args.clang_tidy]
    if args.cmake:
        cfg["cmake"] = args.cmake
    if args.no_tidy:
        cfg["tidy"] = False
    if args.no_format:
        cfg["format"] = False
    return cfg


def _worker_count(jobs):
    """按显式 jobs 计算并行数。

    Args:
        jobs (int): 配置或命令行给出的并行度；0 表示使用默认值。

    Returns:
        int: 实际使用的线程数。
    """
    return jobs if jobs > 0 else DEFAULT_JOBS


def _has_processing(cfg):
    """返回是否需要扫描和处理源码。

    头文件内部步骤要求 ``header_steps = true`` 且 ``format = true``，因此
    跟随 ``format`` 开关，不再单独触发源码扫描；只配了外部命令扩展时不需要
    发现源文件。
    """
    return cfg["format"] or cfg["tidy"]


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
    # 显式配置了 clang_format_config / clang_tidy_config 时不再要求项目根
    # 有默认文件（配置加载阶段已校验显式文件存在）。
    has_format = bool(cfg.get("clang_format_config")) or os.path.isfile(
        os.path.join(cfg["root"], ".clang-format"))
    has_tidy = bool(cfg.get("clang_tidy_config")) or os.path.isfile(
        os.path.join(cfg["root"], ".clang-tidy"))
    if cfg["format"] and not has_format:
        print("[cxx-standardize] warning: .clang-format not found; format disabled")
        cfg["format"] = False
    if cfg["tidy"] and not has_tidy:
        print("[cxx-standardize] warning: .clang-tidy not found; tidy disabled")
        cfg["tidy"] = False
    if not cfg["format"] and not cfg["tidy"] and not has_commands:
        raise StandardizeError(
            "no .clang-format or .clang-tidy found at project root")
    if cfg["format"] and shutil.which(cfg["clang_format"]) is None:
        raise StandardizeError(
            "clang-format not found: {0}".format(cfg["clang_format"]))
    if cfg["format"]:
        validate_style(
            cfg, os.path.join(cfg["root"], ".cxx_standardize_style_probe.cpp"))
    if cfg["tidy"]:
        # 候选列表在这里统一解析并写入 cfg，后续 tidy_fixit 直接复用，
        # 不再逐文件 shutil.which；全部候选缺失时错误信息列出已试候选。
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
    advice = framework_header_advice(output, cfg["root"])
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
        print("[cxx-standardize] apply with: standardize --apply")
    elif changed:
        print("[cxx-standardize] no applicable changes (report-only run)")
    for result in results:
        if not result["ok"]:
            print("[cxx-standardize] FAILED {0}: {1}".format(
                result["path"], result["error"]))


def run(cfg, check=False):
    """发现、并行处理内部步骤、执行外部命令扩展并汇总。

    Args:
        cfg (dict): 完整配置。
        check (bool): 为 True 时存在改动或扩展检查失败即返回 1。

    Returns:
        int: 0 无改动且全部成功；1 发现改动或扩展检查失败；2 有文件
        处理失败或扩展脚本执行错误。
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
        else:
            compile_dir = None
            if cfg["tidy"]:
                compile_dir = prepare_tidy_compile_commands(
                    prepare_compile_commands(cfg, files))

            workers = _worker_count(cfg["jobs"])
            results = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {}
                for path in files:
                    relative = os.path.relpath(path, cfg["root"])
                    future = pool.submit(
                        process_file, cfg, path, relative, compile_dir)
                    futures[future] = relative
                for future in as_completed(futures):
                    try:
                        results.append(future.result())
                    except Exception as exc:
                        results.append({
                            "path": futures[future],
                            "ok": False,
                            "changed": False,
                            "error": str(exc),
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

    Args:
        cfg (dict): 完整配置。
        keep_stage (bool): 为 True 时应用后保留暂存区。

    Returns:
        int: 0 成功。

    Raises:
        StandardizeError: 暂存区缺失、冲突或写回失败。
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
    # 之后重新应用，否则布局重排/注释对齐会被外部命令覆盖。默认关闭时既不
    # 补跑也不改动头文件。
    if cfg.get("extensions") and header_steps_enabled(cfg):
        finalize_header_steps(cfg, discover.discover_files(cfg))
    if not keep_stage:
        staging.clear_stage(cfg)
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
    parser.add_argument("--root", default=os.getcwd(), help="project root")
    add_config_argument(parser, None, "standardize.toml", metavar=None)
    add_jobs_argument(parser, None, "parallel jobs (0 uses the default)")
    parser.add_argument("--exclude", action="append", default=[],
                        help="blacklist path or glob")
    parser.add_argument("--build-dir", default=None,
                        help="directory for compile_commands.json")
    parser.add_argument("--diff", default=None, help="diff output path")
    parser.add_argument("--stage-dir", default=None, help="staged result directory")
    parser.add_argument("--clang-format", default=None,
                        help="clang-format executable")
    parser.add_argument("--clang-tidy", default=None,
                        help="clang-tidy executable (overrides the config "
                             "candidate list)")
    parser.add_argument("--cmake", default=None, help="cmake executable")
    parser.add_argument("--no-tidy", action="store_true", help="skip clang-tidy")
    parser.add_argument("--no-format", action="store_true", help="skip clang-format")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true",
                        help="apply staged results instead of processing")
    action.add_argument("--check", action="store_true",
                        help="return 1 when changes are found")
    parser.add_argument("--keep-stage", action="store_true",
                        help="keep stage directory after apply")
    add_version_argument(parser, "cxx-standardize", __version__)
    return parser


def _run(argv=None):
    """执行一次命令行调用，返回退出码（不含入口层收口）。

    Args:
        argv (list[str] | None): 参数列表；None 表示使用进程参数。

    Returns:
        int: 0 无改动且成功，1 ``--check`` 发现改动，2 配置、工具或用法错误。
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_jobs(parser, args.jobs)
    if args.keep_stage and not args.apply:
        parser.error("--keep-stage requires --apply")
    if args.apply:
        if args.paths:
            parser.error("--apply does not accept paths")
        ignored = [
            flag for flag, present in (
                ("--jobs", args.jobs is not None),
                ("--exclude", bool(args.exclude)),
                ("--build-dir", args.build_dir is not None),
                ("--diff", args.diff is not None),
                ("--clang-format", args.clang_format is not None),
                ("--clang-tidy", args.clang_tidy is not None),
                ("--cmake", args.cmake is not None),
                ("--no-tidy", args.no_tidy),
                ("--no-format", args.no_format),
            ) if present
        ]
        if ignored:
            parser.error(
                "--apply does not accept {0}; only --root, --config, "
                "--stage-dir and --keep-stage apply".format(
                    ", ".join(ignored)))
    try:
        cfg = _load(args)
        if args.apply:
            return apply(cfg, args.keep_stage)
        return run(cfg, args.check)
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
        int: 0 无改动且成功，1 ``--check`` 发现改动，2 配置、工具或用法错误，
        130 用户中断。
    """
    return run_main(_run, argv, "[cxx-standardize]")
