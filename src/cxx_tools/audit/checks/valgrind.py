# -*- coding: utf-8 -*-
"""Valgrind 构建与运行。"""

from __future__ import annotations

from pathlib import Path
import re

from ...common import host
from ..build import Builder, target_names
from ..config import Config
from ..errors import BuildError
from ...common.paths import display_path, ensure_dir
from ...common.process import EXIT_COMMAND_MISSING, CommandResult, which
from ..report import error_result, merge_sections, skipped_result
from ..types import CheckResult
from .lifecycle import (collect_target_sections, resolve_command, run_env,
                        run_program)


def unavailable_reason(cfg: Config) -> str | None:
    """返回"本平台没有 Valgrind"的跳过原因；可用时返回 None。

    Valgrind 没有原生 Windows 版本，``os.killpg`` 之类的 POSIX 设施在
    Windows 上也不存在；在 Windows 上启用这一项只能是明确跳过，而不是
    构建/运行失败。注册表的预检也读这个函数，避免拿"这一项本来就不会跑"
    的构建环境去拦路（退出 2）。

    Args:
        cfg (Config): 完整配置对象（当前判定与配置内容无关）。

    Returns:
        str | None: Windows 上返回跳过原因，POSIX 上返回 None。
    """
    if host.is_windows():
        return ("Windows 上没有原生 Valgrind（Valgrind 仅支持 Linux 与类 Unix 系统），"
                "本项在 Windows 上不执行；如需运行期内存检查，请在 Linux 上跑 "
                "valgrind 检查，或设 [valgrind].enabled = false")
    return None


def _valgrind_args(cfg: Config, log_path: Path,
                   command: list[str]) -> list[str]:
    """构造 Valgrind 命令行参数。

    Args:
        cfg (Config): 完整配置对象。
        log_path (Path): Valgrind 日志路径。
        command (list[str]): 被测程序命令。

    Returns:
        list[str]: 完整的 valgrind 命令行。
    """
    args = ["valgrind", "--tool=" + cfg.valgrind.tool,
            "--log-file=" + str(log_path)]
    if cfg.valgrind.tool == "memcheck":
        if "leaks" in cfg.valgrind.checks:
            args += ["--leak-check=full", "--show-leak-kinds=all"]
        if "uninitialized" in cfg.valgrind.checks:
            args += ["--track-origins=yes"]
    args += cfg.valgrind.extra_args
    args += command
    return args


def has_valgrind_error(details: str) -> bool:
    """判断 Valgrind 日志是否报告错误或确定泄漏。

    Args:
        details (str): Valgrind 日志文本。

    Returns:
        bool: ERROR SUMMARY 非零或 definitely lost 非零时返回 True。
    """
    return bool(re.search(r"ERROR SUMMARY:\s*[1-9]", details)) or bool(
        re.search(r"definitely lost:\s*[1-9]", details))


def _run_valgrind_target(cfg: Config, target_name: str, report: Path,
                         use_hooks: bool
                         ) -> tuple[CommandResult, Path, str, bool]:
    """构建并运行单个 Valgrind target。"""
    target = Builder(cfg).build_debug(target_name)
    command = resolve_command(cfg, cfg.valgrind.command, target)
    command.extend(cfg.valgrind.target_args.get(target_name, []))
    log_path = report.with_suffix(".valgrind.log")
    if log_path.exists():
        # 上一次运行的日志不能被当成本次结果；valgrind 没来得及写日志时
        # （参数错误、启动失败）必须表现为失败，而不是读旧文件放行。
        log_path.unlink()
    env = run_env(cfg, cfg.valgrind.env)
    result = run_program(
        cfg, cfg.valgrind, _valgrind_args(cfg, log_path, command), env,
        report, use_hooks)
    details = (log_path.read_text(encoding="utf-8", errors="replace")
               if log_path.is_file() else "")
    bad = (not log_path.is_file()) or has_valgrind_error(details)
    return result, target, details, bad


def run_valgrind(cfg: Config) -> CheckResult:
    """构建 Debug 版本并运行 Valgrind，生成 txt 报告。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；缺 valgrind 时标记为 skipped。
    """
    report = cfg.valgrind.report
    reason = unavailable_reason(cfg)
    if reason is not None:
        # 平台不支持要先于目标/工具判断：Windows 上即使有人把 valgrind 放进
        # PATH（例如 WSL 的 wrapper）也不应该真去跑它。
        return skipped_result(report, "valgrind", "Valgrind", reason)
    try:
        targets = target_names(cfg, cfg.valgrind)
    except BuildError as exc:
        return error_result(report, "valgrind", "Valgrind", str(exc))
    if which("valgrind") is None:
        # 先判工具再构建：缺 valgrind 时不必白跑一次 Debug 构建。单 target 和
        # 多 target 因此得到同一个结论。
        return skipped_result(
            report, "valgrind", "Valgrind",
            "未找到 valgrind；请安装 valgrind 或把它加入 PATH")

    if len(targets) == 1:
        try:
            result, target, details, bad = _run_valgrind_target(
                cfg, targets[0], report, True)
        except BuildError as exc:
            return error_result(report, "valgrind", "Valgrind", str(exc))
        if result.returncode == EXIT_COMMAND_MISSING:
            # valgrind 本身没装：这一项跑不起来，不是代码有问题
            return skipped_result(
                report, "valgrind", "Valgrind",
                result.output or "未找到 valgrind")
        report.write_text(
            "# Valgrind\n\n" + (details or "（未找到 Valgrind 日志）") + "\n",
            encoding="utf-8")
        return CheckResult(
            "valgrind", report, result.returncode == 0 and not bad,
            "退出码={0}，工具={1}，目标={2}".format(
                result.returncode, cfg.valgrind.tool,
                display_path(target, cfg.project.root)))

    def _runner(target_name: str,
                target_report: Path) -> tuple[CommandResult, Path, str, bool]:
        """运行一个 target；失败信息由分节汇总。"""
        return _run_valgrind_target(cfg, target_name, target_report, False)

    sections, failed = collect_target_sections(
        targets, report, _runner, "（未找到 Valgrind 日志）")
    text = merge_sections("Valgrind", sections)
    ensure_dir(report.parent)
    report.write_text(text, encoding="utf-8")
    return CheckResult(
        "valgrind", report, not failed,
        "目标数={0}，失败={1}，工具={2}".format(
            len(targets), len(failed), cfg.valgrind.tool))
