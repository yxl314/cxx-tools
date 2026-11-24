# -*- coding: utf-8 -*-
"""cxx-audit 命令行入口和子命令分发。"""

from __future__ import annotations

import argparse
import dataclasses
from pathlib import Path
from shutil import which
import sys
from ..common.cli import (DEFAULT_JOBS, add_config_argument,
                          add_jobs_argument, add_mode_arguments,
                          add_version_argument, run_main, validate_jobs)
from .checks.builds import build_variant
from .errors import BuildError
from ..common.errors import ConfigError
from .types import is_failure, result_label
from .config.parse import load_config
from .preflight import check_config, print_plan
from .registry import CHECKS, enabled_checks, find
from .report import write_summary, write_text_summary
from cxx_tools import __version__


# "全跳过"总结行里通用原因标签的最大长度；平台/缺工具原因有专门短标签，
# 只有未知情况才落到这里，截断避免撑爆一行。
SUMMARY_TAG_LIMIT = 60


def _config(args: argparse.Namespace):
    """从命令行参数加载配置。"""
    return load_config(Path(args.config).expanduser())


def _print_entries(entries):
    """打印检查结果摘要。"""
    for e in entries:
        print(f"[{result_label(e)}] {e.name}: {e.summary}")
        print(f"       {e.report}")


def cmd_check(cfg, name: str) -> int:
    """执行单个检查子命令。

    Args:
        cfg: 完整配置对象。
        name: 检查名，须在注册表里。

    Returns:
        int: 0 通过（含跳过），1 检查失败，2 构建失败。
    """
    result = find(name).run(cfg)
    _print_entries([result])
    if result.build_error:
        return 2
    return 1 if is_failure(result) else 0


def cmd_build(cfg, kind: str) -> int:
    """构建一种检查变体的产物，不运行程序。

    Args:
        cfg: 完整配置对象。
        kind (str): ``asan``、``ubsan`` 或 ``debug``。

    Returns:
        int: 0 成功；2 目标缺失或构建失败。
    """
    config_kind = kind
    try:
        artifact = build_variant(cfg, config_kind)
    except BuildError as exc:
        print(f"[FAIL] 构建 {kind}: {exc}", file=sys.stderr)
        return 2
    print(f"[BUILT] {kind}: {artifact}")
    return 0


def _skip_tag(spec, cfg, entry) -> str:
    """给"全跳过"总结行生成短原因标签（只用于提示，不参与判定）。

    Args:
        spec: 该检查的 :class:`CheckSpec`。
        cfg: 完整配置对象。
        entry: 该检查的 :class:`CheckResult`。

    Returns:
        str: 形如 ``platform unsupported``、``missing tool: pmd`` 的短标签。
    """
    if spec.unsupported(cfg) is not None:
        return "platform unsupported"
    missing = [tool.name for tool in spec.tools(cfg)
               if not tool.required and which(tool.name) is None]
    if missing:
        return "missing tool: " + ",".join(missing)
    lines = (entry.skip_reason or entry.summary).strip().splitlines()
    return lines[0][:SUMMARY_TAG_LIMIT] if lines else "skipped"


def _print_skipped_all(cfg, runs) -> None:
    """全跳过时逐条打印原因，并给出可操作的总结行。

    Args:
        cfg: 完整配置对象。
        runs (list): ``(CheckSpec, CheckResult)`` 列表。
    """
    for _spec, entry in runs:
        reason = entry.skip_reason or entry.summary
        print(f"[skip] {entry.name}: {reason}")
    tags = ", ".join(
        "{0} ({1})".format(entry.name, _skip_tag(spec, cfg, entry))
        for spec, entry in runs)
    print("no check was executed; {0} skipped: {1}".format(len(runs), tags))


def cmd_all(cfg) -> int:
    """执行所有启用检查、构建启用的变体并写 summary。

    没有任何检查真正执行（全部 SKIPPED）时不能报通过：返回 2 并逐条打印
    "哪个检查被跳过、为什么"，summary 里 ``ok`` 为 false、``skipped_all``
    为 true。单检查子命令不受影响（显式只跑一项时 SKIPPED 有明确输出）。

    Args:
        cfg: 完整配置对象。

    Returns:
        int: 0 有检查执行且全部通过，1 有检查失败，2 没有任何检查被执行
            或构建失败。
    """
    runs = [(spec, spec.run(cfg)) for spec in enabled_checks(cfg)]
    entries = [entry for _spec, entry in runs]
    failed = any(is_failure(entry) for entry in entries)
    executed = [entry for entry in entries if not entry.skipped]
    summary = write_summary(cfg.reports.dir, entries)
    text = write_text_summary(cfg.reports.dir, entries)
    _print_entries(entries)
    if not executed:
        # 1 与 2 同时出现时 2 优先：没执行任何检查，就不该用"通过/失败"表述。
        _print_skipped_all(cfg, runs)
        print(f"summary: {summary}")
        print(f"summary: {text}")
        return 2
    print(f"summary: {summary}")
    print(f"summary: {text}")
    if any(entry.build_error for entry in entries):
        return 2
    return 1 if failed else 0


def _global_parser() -> argparse.ArgumentParser:
    """构造可重复挂载的全局参数解析器（不注册 help）。

    Returns:
        argparse.ArgumentParser: 含 ``-c/--jobs/--clang-tidy`` 与模式开关的
        parent parser；顶层与各子命令共用，保证全局参数写在子命令前后都成立。
    """
    parser = argparse.ArgumentParser(add_help=False)
    add_config_argument(parser, "audit.toml",
                        "TOML config (default: audit.toml)")
    add_jobs_argument(parser, None,
                      "parallel clang-tidy/build jobs "
                      "(default: config value; 0 uses %d)" % DEFAULT_JOBS)
    parser.add_argument("--clang-tidy", default=None,
                        help="clang-tidy executable (overrides "
                             "[tidy].clang_tidy; use the TOML list form for "
                             "candidate probing)")
    add_mode_arguments(
        parser, "validate configuration without building",
        "validate configuration and print the plan without building",
        exclusive=True)
    return parser


def build_parser() -> argparse.ArgumentParser:
    """构造 argparse 命令行解析器。

    全局参数通过 parent parser 同时注册在顶层与每个子命令上，因此
    ``cxx-audit -c x.toml tidy`` 与 ``cxx-audit tidy -c x.toml`` 等价；
    子命令解析器不覆盖顶层已给出的值（argparse 默认值不会覆盖已有属性）。

    Returns:
        argparse.ArgumentParser: 已注册全局参数与全部子命令的解析器。
    """
    common = _global_parser()
    # 子命令用同一组参数但默认值设为 SUPPRESS：否则 argparse 会在子命令解析
    # 阶段重新写入默认值，把写在子命令之前的 -c/--jobs 覆盖掉。
    sub_options = _global_parser()
    for action in sub_options._actions:
        action.default = argparse.SUPPRESS
    parser = argparse.ArgumentParser(
        prog="cxx-audit", description="C++/Qt audit helper",
        parents=[common])
    add_version_argument(parser, "cxx-audit", __version__)
    sub = parser.add_subparsers(dest="command", required=False)
    help_text = {
        "asan": "build ASan version",
        "ubsan": "build UBSan version",
        "debug": "build Debug version",
    }
    for spec in CHECKS:
        sub.add_parser(
            spec.name, parents=[sub_options],
            help=help_text.get(spec.name, f"{spec.name} checks"))
    sub.add_parser(
        "all", parents=[sub_options],
        help="run checks and build enabled variants")
    p = sub.add_parser("build", parents=[sub_options], help="build only")
    p.add_argument("--kind", choices=["asan", "ubsan", "debug"],
                   required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口，返回进程退出码。

    入口层契约（Windows stdio 与 Ctrl-C → 130）统一由
    :func:`cxx_tools.common.cli.run_main` 收口，与另外三个工具一致。
    ``python -m cxx_tools.audit`` 与安装后的 ``cxx-audit`` 都走这个函数。

    Args:
        argv (list[str] | None): 参数列表；None 表示使用进程参数。

    Returns:
        int: 0 通过，1 检查失败，2 配置/构建/用法错误，130 用户中断。
    """
    return run_main(_run, argv, "[cxx-audit]")


def _run(argv: list[str] | None = None) -> int:
    """执行一次命令行调用；中断由 :func:`main` 统一处理。

    Args:
        argv (list[str] | None): 参数列表；None 表示使用进程参数。

    Returns:
        int: 0 通过，1 检查失败，2 配置/构建/用法错误。
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_jobs(parser, args.jobs)
    if args.check_config and args.command:
        parser.error("--check-config cannot be combined with a command")
    if args.dry_run and not args.command:
        parser.error("--dry-run requires a command")
    if not args.check_config and not args.command:
        parser.error("a command is required")
    try:
        cfg = _config(args)
    except (ConfigError, OSError) as exc:
        print(f"[cxx-audit] config error: {exc}", file=sys.stderr)
        return 2
    # 命令行覆盖用 dataclasses.replace 生成新配置，而不是就地改写：
    # 配置是"读进来就不再变"的值对象，任何模块都不该在半路改它。
    tidy_overrides = {}
    if args.jobs is not None:
        # 0 与 ci/pkg/standardize 一致，表示本次使用默认并行度，而不是
        # 保留配置值。
        cfg = dataclasses.replace(
            cfg, project=dataclasses.replace(
                cfg.project, jobs=args.jobs or DEFAULT_JOBS))
    if args.clang_tidy:
        # 命令行只给一个命令名：等价于单元素候选列表（与配置字符串语义一致）。
        tidy_overrides["clang_tidy"] = [args.clang_tidy]
    if tidy_overrides:
        cfg = dataclasses.replace(
            cfg, tidy=dataclasses.replace(cfg.tidy, **tidy_overrides))
    try:
        if args.check_config:
            check_config(cfg, "all", validate_only=True)
            print("[cxx-audit] check-config: ok")
            return 0
        kind = getattr(args, "kind", None)
        # 所有可执行命令都先过同一道预检：同一份坏配置不能因为入口不同
        # 得到 0/1/2 三种退出码。
        check_config(cfg, args.command, kind)
        if args.dry_run:
            print_plan(cfg, args.command, kind)
            return 0
        if args.command == "build":
            return cmd_build(cfg, args.kind)
        if args.command == "all":
            return cmd_all(cfg)
        return cmd_check(cfg, args.command)
    except BuildError as exc:
        print(f"[cxx-audit] build error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        # 报告写入、目录创建等文件系统失败既不是配置错误也不是构建错误，
        # 单独报出来，不要统统标成 "build error"。
        print(f"[cxx-audit] error: {exc}", file=sys.stderr)
        return 2
    except ConfigError as exc:
        print(f"[cxx-audit] config error: {exc}", file=sys.stderr)
        return 2
