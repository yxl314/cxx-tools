# -*- coding: utf-8 -*-
"""cxx-audit 命令行入口、检查选择与结果汇总。"""

import argparse
from pathlib import Path
from shutil import which
import sys
from ..common.cli import (add_config_argument, add_mode_arguments,
                          add_version_argument, run_main)
from .errors import BuildError
from ..common.errors import ConfigError
from .types import is_failure, result_label
from .config.parse import load_config
from .preflight import check_config, print_plan
from .registry import CHECKS, select_checks
from .report import invalidate_summary, write_summary, write_text_summary
from cxx_tools import __version__


# "全跳过"总结行里通用原因标签的最大长度；平台/缺工具原因有专门短标签，
# 只有未知情况才落到这里，截断避免撑爆一行。
SUMMARY_TAG_LIMIT = 60

# 位置参数允许的检查名。不用 argparse 的 choices：Python 3.11 会把
# nargs="*" 的默认空列表当成一个待校验的值，导致不写检查名时误报
# "invalid choice: []"；改用 type 逐项校验（见 _check_name）。
_CHECK_NAMES = tuple(spec.name for spec in CHECKS) + ("all",)


#: 构建失败时在终端额外回显的构建输出行数。
#:
#: 构建变体没有报告文件（文档约定只输出产物路径），完整输出只保留在
#: ``CheckResult.details`` 与 ``summary.json`` 里；CLI 只打印摘要时用户
#: 看不到编译器错误，因此失败时额外回显末尾若干行（完整内容仍以
#: ``details``/``summary.json`` 为准）。
BUILD_DETAIL_TAIL_LINES = 20


def _print_entries(entries):
    """打印检查结果摘要；构建失败时额外回显输出尾部。"""
    for e in entries:
        print(f"[{result_label(e)}] {e.name}: {e.summary}")
        print(f"       {e.report}")
        if e.build_error and e.details:
            tail = e.details.strip().splitlines()[-BUILD_DETAIL_TAIL_LINES:]
            for line in tail:
                print(f"       {line}")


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


def _run_specs(cfg, specs, write_summary_files=True,
               skipped_all_is_error=True) -> int:
    """执行一组检查并按需要写 summary。

    Args:
        cfg: 完整配置对象。
        specs: 要执行的 ``CheckSpec`` 序列。
        write_summary_files (bool): 是否写 ``summary.txt`` / ``summary.json``。
            单项检查不产生 summary，并删除上一次运行残留的 summary（避免
            CI 读到陈旧判定）；组合与 ``all`` 写 summary。
        skipped_all_is_error (bool): 全部检查都被跳过时是否返回 2。组合与
            ``all`` 为 True；单项显式检查允许返回 0，SKIPPED 不算失败。

    Returns:
        int: 0 有检查执行且全部通过（或单项跳过），1 有检查失败，
        2 没有检查可执行（仅组合/all）或构建失败。
    """
    # 单项检查不写 summary：先失效旧 summary，避免它与本次报告并存、
    # 让 CI 读到上一次 all/组合运行的陈旧判定。
    stale = ([] if write_summary_files
             else invalidate_summary(cfg.reports.dir))
    runs = [(spec, spec.run(cfg)) for spec in specs]
    entries = [entry for _spec, entry in runs]
    failed = any(is_failure(entry) for entry in entries)
    executed = [entry for entry in entries if not entry.skipped]
    summary_paths = ()
    if write_summary_files:
        summary_paths = (
            write_summary(cfg.reports.dir, entries),
            write_text_summary(cfg.reports.dir, entries),
        )
    _print_entries(entries)
    if not executed:
        # 全跳过时不能把“没有任何检查执行”说成通过；但单项显式检查的
        # SKIPPED 返回 0。
        if skipped_all_is_error:
            _print_skipped_all(cfg, runs)
        if write_summary_files:
            for path in summary_paths:
                print(f"summary: {path}")
        return 2 if skipped_all_is_error else 0
    if write_summary_files:
        for path in summary_paths:
            print(f"summary: {path}")
    for path in stale:
        print(f"summary: removed stale {path}")
    if any(entry.build_error for entry in entries):
        return 2
    return 1 if failed else 0


def cmd_checks(cfg, names: list[str]) -> int:
    """执行一个或多个具名检查。

    Args:
        cfg: 完整配置对象。
        names: 检查名列表；``all`` 不能与其它名称混用，由 CLI 先行拒绝。

    Returns:
        int: 0 通过（单项 SKIPPED 也算通过），1 检查失败，2 构建失败或
            组合中没有任何检查执行。
    """
    specs = select_checks(names)
    write_summary = len(specs) > 1
    return _run_specs(
        cfg, specs, write_summary_files=write_summary,
        skipped_all_is_error=write_summary)


def _check_name(value):
    """校验单个检查名（供 argparse 的 ``type`` 逐项调用）。

    Args:
        value (str): 命令行给出的检查名。

    Returns:
        str: 原样返回的检查名。

    Raises:
        argparse.ArgumentTypeError: 名称既不在注册表里也不是 ``all``。
    """
    if value not in _CHECK_NAMES:
        raise argparse.ArgumentTypeError(
            "invalid choice: {0!r} (choose from {1})".format(
                value, ", ".join(repr(name) for name in _CHECK_NAMES)))
    return value


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 支持一个或多个检查名的解析器。
    """
    parser = argparse.ArgumentParser(
        prog="cxx-audit", description="C++/Qt audit helper",
        epilog=("checks: compat, tidy, cpd, asan, asan-test, ubsan, "
                "ubsan-test, debug; 'all' expands to every registered check"))
    add_config_argument(parser, "audit.toml",
                        "TOML config (default: audit.toml)")
    add_mode_arguments(
        parser,
        "validate configuration without building (optional check names "
        "select a subset)",
        "validate configuration and print the plan without building",
        exclusive=True)
    parser.add_argument(
        "checks", nargs="*", metavar="CHECK", type=_check_name,
        help="one or more checks; use all for every registered check")
    add_version_argument(parser, "cxx-audit", __version__)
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
    if args.check_config and "all" in args.checks:
        parser.error("--check-config does not accept 'all'; omit checks "
                     "to validate every registered check")
    if args.dry_run and not args.checks:
        parser.error("--dry-run requires at least one check")
    if not args.check_config and not args.checks:
        parser.error("at least one check is required")
    if "all" in args.checks and len(args.checks) > 1:
        parser.error("'all' cannot be combined with individual checks")
    try:
        cfg = load_config(Path(args.config).expanduser())
    except (ConfigError, OSError) as exc:
        print(f"[cxx-audit] config error: {exc}", file=sys.stderr)
        return 2
    try:
        commands = None if args.check_config and not args.checks else args.checks
        # 所有入口都先过同一道预检：同一份坏配置不能因为入口不同得到
        # 0/1/2 三种退出码。
        check_config(cfg, commands)
        if args.check_config:
            print("[cxx-audit] check-config: ok")
            return 0
        if args.dry_run:
            print_plan(cfg, commands)
            return 0
        return cmd_checks(cfg, args.checks)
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
