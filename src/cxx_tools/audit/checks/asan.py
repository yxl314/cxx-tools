# -*- coding: utf-8 -*-
"""AddressSanitizer 构建与运行。"""

from __future__ import annotations

import os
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


def compiler_family(compiler: str) -> str:
    """按编译器命令名判断工具链家族，用于平台能力判定。

    ``clang-cl`` 走 MSVC 兼容命令行与 ABI，归类为 ``msvc``；其余含
    ``clang`` 的命令归 ``clang``（MinGW/GNU 风格目标）。

    Args:
        compiler (str): 编译器命令或路径，例如 ``clang++``、``cl.exe``。

    Returns:
        str: ``clang``、``msvc``、``gcc`` 或 ``unknown``。
    """
    name = os.path.basename(str(compiler).replace("\\", "/")).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if "clang-cl" in name or "clang_cl" in name:
        return "msvc"
    if "clang" in name:
        return "clang"
    if name == "cl" or "msvc" in name:
        return "msvc"
    if "g++" in name or "gcc" in name or name in ("c++", "cc"):
        return "gcc"
    return "unknown"


# Windows 上不可用的原因：本工具没有实现/验证 Windows 的 ASan 构建与运行
# 路径（策略），括号里是当前工具链的具体限制，便于用户判断要不要换平台。
_WINDOWS_ASAN_REASONS = {
    "clang": ("检测到 clang（MinGW/GNU 目标）：链接时缺 ASan 运行期库"
              "（libclang_rt.asan_dynamic），且 LeakSanitizer 在 Windows 上没有实现"),
    "gcc": ("检测到 MinGW GCC：默认 cxxflags 里的 "
            "-fsanitize-address-use-after-return=always 是 Clang 选项"
            "（实测 g++ 报 unrecognized option），ASan 运行期在 Windows 上也不可靠"),
    "msvc": ("检测到 MSVC 风格编译器（cl/clang-cl）：当前 [asan].cxxflags/ldflags "
             "是 GNU 风格参数，本工具没有实现 MSVC 风格参数的 ASan 构建路径"),
    "unknown": "未识别的编译器，本工具没有实现 Windows 上的 ASan 构建/运行路径",
}


def unavailable_reason(cfg: Config) -> str | None:
    """返回本平台 ASan 检查不可用的原因；可用时返回 None。

    这是策略性跳过：本工具没有实现/验证 Windows 的 ASan 构建与运行路径
    （运行期库、LeakSanitizer、MSVC 参数风格等限制见具体原因）。预检据此
    跳过构建环境校验，运行时返回 SKIPPED 并打印原因，而不是把"平台不支持"
    记成"代码有问题"。

    Args:
        cfg (Config): 完整配置对象，用其 ``asan.compiler`` 区分工具链家族。

    Returns:
        str | None: Windows 上返回跳过原因，POSIX 上返回 None。
    """
    if not host.is_windows():
        return None
    family = compiler_family(cfg.asan.compiler)
    return ("本工具未在 Windows 上实现/验证 ASan 构建与运行路径：{0}。"
            "请在 Linux 上运行 asan 检查，或设 [asan].enabled = false".format(
                _WINDOWS_ASAN_REASONS[family]))


def _asan_options(report: Path, checks: list[str],
                  options: dict[str, str]) -> str:
    """把配置组合成 ASAN_OPTIONS 字符串。"""
    values: dict[str, str] = {
        "abort_on_error": "0",
        "symbolize": "1",
        "verify_asan_link_order": "0",
    }
    values["detect_leaks"] = "1" if "detect_leaks" in checks else "0"
    if "detect_stack_use_after_return" in checks:
        values["detect_stack_use_after_return"] = "1"
    values.update({str(k): str(v) for k, v in options.items()})
    values["log_path"] = str(report.with_suffix(""))
    return ":".join(f"{k}={v}" for k, v in values.items())


def has_asan_error(details: str) -> bool:
    """判断 ASan 日志是否包含真实错误。

    Args:
        details (str): ASan 日志文本。

    Returns:
        bool: 含 AddressSanitizer/LeakSanitizer 错误时返回 True。只匹配
        错误行，避免把 ``verbosity`` 产生的普通信息判成失败。
    """
    return ("ERROR: AddressSanitizer" in details
            or "ERROR: LeakSanitizer" in details
            or "AddressSanitizer:DEADLYSIGNAL" in details)


def _collect_asan(report: Path) -> None:
    """合并 ASan 按 PID 生成的报告文件。"""
    base = report.with_suffix("")
    files = []
    for path in sorted(base.parent.glob(base.name + "*")):
        suffix = path.name[len(base.name):]
        if suffix.startswith("."):
            suffix = suffix[1:]
        if not suffix or suffix.isdigit():
            files.append(path)
    ensure_dir(report.parent)
    with report.open("w", encoding="utf-8") as out:
        out.write("# ASan\n\n")
        if not files:
            out.write("（未找到 ASan 报告文件）\n")
        for path in files:
            out.write(f"## {path}\n")
            try:
                out.write(
                    path.read_text(encoding="utf-8", errors="replace") + "\n")
            except OSError as exc:
                out.write(f"(read failed: {exc})\n")


def _clear_asan_logs(report: Path) -> None:
    """清理旧 ASan 按 PID 生成的日志。"""
    base = report.with_suffix("")
    for old in base.parent.glob(base.name + ".*"):
        suffix = old.name[len(base.name):].lstrip(".")
        if suffix.isdigit():
            try:
                old.unlink()
            except OSError:
                pass


def _run_asan_target(cfg: Config, target_name: str, report: Path,
                     use_hooks: bool) -> tuple[CommandResult, Path, str, bool]:
    """构建并运行单个 ASan target。"""
    target = Builder(cfg).build_asan(target_name)
    _clear_asan_logs(report)
    env = run_env(cfg, cfg.asan.env)
    env["ASAN_OPTIONS"] = _asan_options(
        report, cfg.asan.checks, cfg.asan.options)
    command = resolve_command(cfg, cfg.asan.command, target)
    command.extend(cfg.asan.target_args.get(target_name, []))
    result = run_program(cfg, cfg.asan, command, env, report, use_hooks)
    _collect_asan(report)
    details = (report.read_text(encoding="utf-8", errors="replace")
               if report.is_file() else "")
    # 只把真正的错误行判红。verbosity 选项会产生 "AddressSanitizer: failed to
    # intercept ..." 这类正常运行信息，不能按前缀一刀切。
    bad = has_asan_error(details)
    return result, target, details, bad


def run_asan(cfg: Config) -> CheckResult:
    """构建并运行 ASan 版本，生成 txt 报告。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；构建、退出码或 ASan/LSan 诊断失败时判红。
    """
    report = cfg.asan.report
    reason = unavailable_reason(cfg)
    if reason is not None:
        # 平台不支持要先于目标/构建判断：Windows 上不应该先报"没有配置
        # target"，更不应该白跑一次构建。
        return skipped_result(report, "asan", "ASan", reason)
    try:
        targets = target_names(cfg, cfg.asan)
    except BuildError as exc:
        return error_result(report, "asan", "ASan", str(exc))

    if len(targets) == 1:
        try:
            result, target, details, bad = _run_asan_target(
                cfg, targets[0], report, True)
        except BuildError as exc:
            return error_result(report, "asan", "ASan", str(exc))
        env_blocked = "AddressSanitizer: CHECK failed" in details
        summary = "退出码={0}，目标={1}".format(
            result.returncode, display_path(target, cfg.project.root))
        if env_blocked:
            summary += "，ASan 运行期被环境阻塞"
        return CheckResult(
            "asan", report, result.returncode == 0 and not bad, summary)

    def _runner(target_name: str,
                target_report: Path) -> tuple[CommandResult, Path, str, bool]:
        """运行一个 target；失败信息由分节汇总。"""
        return _run_asan_target(cfg, target_name, target_report, False)

    sections, failed = collect_target_sections(
        targets, report, _runner, "（无 ASan 报告）")
    text = merge_sections("ASan", sections)
    ensure_dir(report.parent)
    report.write_text(text, encoding="utf-8")
    env_blocked = "AddressSanitizer: CHECK failed" in text
    summary = "目标数={0}，失败={1}".format(len(targets), len(failed))
    if env_blocked:
        summary += "，ASan 运行期被环境阻塞"
    return CheckResult("asan", report, not failed, summary)
