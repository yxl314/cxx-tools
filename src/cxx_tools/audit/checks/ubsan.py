# -*- coding: utf-8 -*-
"""UndefinedBehaviorSanitizer 构建与运行。"""

from __future__ import annotations

from pathlib import Path

from ...common import host
from ..build import Builder, target_names
from ..config import Config
from ..errors import BuildError
from ...common.paths import display_path, ensure_dir
from ...common.process import CommandResult
from ..report import error_result, merge_sections, skipped_result
from ..types import CheckResult
from .lifecycle import (collect_target_sections, resolve_command, run_env,
                        run_program)


# UBSan 没有独立的"工具"；它由编译器插桩，构建和链接都必须带同一组
# -fsanitize= 参数。这里只判定平台，不复制编译器家族判断：
# Windows 上的 ASan 路径同样按策略跳过，UBSan 保持一致。
_WINDOWS_REASON = (
    "本工具未在 Windows 上实现/验证 UBSan 构建与运行路径"
    "（MSVC 不支持 UBSan，MinGW/Clang 的 UBSan 运行期也未在本项目中验证）。"
    "请在 Linux 上运行 ubsan 检查，或设 [ubsan].enabled = false")


def unavailable_reason(cfg: Config) -> str | None:
    """返回本平台 UBSan 检查不可用的原因；可用时返回 None。

    Args:
        cfg (Config): 完整配置对象（当前判定与配置内容无关）。

    Returns:
        str | None: Windows 上返回跳过原因，POSIX 上返回 None。
    """
    if host.is_windows():
        return _WINDOWS_REASON
    return None


def _ubsan_options(options: dict[str, str]) -> str:
    """把配置组合成 ``UBSAN_OPTIONS`` 字符串。

    ``print_stacktrace`` 和 ``halt_on_error`` 是安全默认值；用户 ``options``
    最后写入，可以覆盖它们。失败判定不只看退出码：即使项目把 recover 打开、
    进程返回 0，报告里出现 ``runtime error`` 仍然判红。

    Args:
        options (dict[str, str]): ``[ubsan].options``。

    Returns:
        str: 冒号分隔的环境变量值。
    """
    values: dict[str, str] = {
        "print_stacktrace": "1",
        "halt_on_error": "1",
    }
    values.update({str(key): str(value) for key, value in options.items()})
    return ":".join("{0}={1}".format(key, value)
                    for key, value in values.items())


def has_ubsan_error(details: str) -> bool:
    """判断 UBSan 运行日志是否报告了未定义行为。

    Args:
        details (str): 运行日志文本。

    Returns:
        bool: 出现 ``runtime error`` 或 ``UndefinedBehaviorSanitizer`` 时
        返回 True。
    """
    return ("runtime error:" in details
            or "UndefinedBehaviorSanitizer" in details)


def _read_run_logs(report: Path) -> str:
    """读取运行生命周期写出的 stdout/stderr 日志。

    UBSan 的诊断默认输出到 stderr；不强制 ``log_path``，避免不同 sanitizer
    运行期对 ``log_path`` 支持不一致。stdout 也一并收进报告，便于定位程序
    在报错前打印的上下文。

    Args:
        report (Path): 汇总报告路径，用于派生运行日志路径。

    Returns:
        str: 合并后的日志；两个文件都不存在时返回占位文本。
    """
    parts = []
    for label, suffix in (("stdout", "-stdout.log"),
                          ("stderr", "-stderr.log")):
        path = report.with_name(report.stem + suffix)
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            text = "（读取失败：{0}）".format(exc)
        if text.strip():
            parts.append("## {0}\n\n{1}".format(label, text.rstrip("\n")))
    return "\n\n".join(parts) if parts else "（未找到 UBSan 运行日志）"


def _run_ubsan_target(cfg: Config, target_name: str, report: Path,
                      use_hooks: bool
                      ) -> tuple[CommandResult, Path, str, bool]:
    """构建并运行单个 UBSan target。"""
    target = Builder(cfg).build_ubsan(target_name)
    command = resolve_command(cfg, cfg.ubsan.command, target)
    command.extend(cfg.ubsan.target_args.get(target_name, []))
    env = run_env(cfg, cfg.ubsan.env)
    env["UBSAN_OPTIONS"] = _ubsan_options(cfg.ubsan.options)
    result = run_program(
        cfg, cfg.ubsan, command, env, report, use_hooks)
    details = _read_run_logs(report)
    return result, target, details, has_ubsan_error(details)


def run_ubsan(cfg: Config) -> CheckResult:
    """构建并运行 UBSan 版本，生成 txt 报告。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；构建失败、退出码非 0 或日志含 UBSan 诊断时
        判红；Windows 上标记为 skipped。
    """
    report = cfg.ubsan.report
    reason = unavailable_reason(cfg)
    if reason is not None:
        # 平台不支持要先于目标/构建判断：Windows 上不应该先报"没有配置
        # target"，更不应该白跑一次构建。
        return skipped_result(report, "ubsan", "UBSan", reason)
    try:
        targets = target_names(cfg, cfg.ubsan)
    except BuildError as exc:
        return error_result(report, "ubsan", "UBSan", str(exc))

    if len(targets) == 1:
        try:
            result, target, details, bad = _run_ubsan_target(
                cfg, targets[0], report, True)
        except BuildError as exc:
            return error_result(report, "ubsan", "UBSan", str(exc))
        ensure_dir(report.parent)
        report.write_text("# UBSan\n\n" + details + "\n", encoding="utf-8")
        return CheckResult(
            "ubsan", report, result.returncode == 0 and not bad,
            "退出码={0}，目标={1}，检查={2}".format(
                result.returncode,
                display_path(target, cfg.project.root),
                ",".join(cfg.ubsan.checks)))

    def _runner(target_name: str,
                target_report: Path) -> tuple[CommandResult, Path, str, bool]:
        """运行一个 target；失败信息由分节汇总。"""
        return _run_ubsan_target(cfg, target_name, target_report, False)

    sections, failed = collect_target_sections(
        targets, report, _runner, "（未找到 UBSan 运行日志）")
    text = merge_sections("UBSan", sections)
    ensure_dir(report.parent)
    report.write_text(text, encoding="utf-8")
    return CheckResult(
        "ubsan", report, not failed,
        "目标数={0}，失败={1}，检查={2}".format(
            len(targets), len(failed), ",".join(cfg.ubsan.checks)))
