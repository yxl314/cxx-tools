# -*- coding: utf-8 -*-
"""进程生命周期：起进程、跑钩子、等退出、超时收尾。

ASan/UBSan 与 Valgrind 的差别只在"构建什么、报告从哪里读"；运行环境、钩子
选择、多 target 的报告分节都在这里收成一份实现，各检查项不再各写一遍。
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable

from ...common import host
from ..config.model import Config
from ..config.model import LifecycleConfig
from ..errors import BuildError
from ...common.paths import ensure_dir
from ...common.process import (EXIT_CANNOT_EXECUTE, EXIT_COMMAND_MISSING,
                       EXIT_TIMEOUT, CommandResult, run_shell_command)


def pick(specific: int | None, fallback: int) -> int:
    """返回本检查自己的配置值，未配置时取 [run] 的缺省。

    用 None 而不是 0 表示"未配置"：0 可能是合法值，且 ``x or fallback``
    会把 0 当成没配。

    Args:
        specific (int | None): 本检查的配置值，None 表示未配置。
        fallback (int): [run] 里的缺省值。

    Returns:
        int: 本检查的值；本检查未配置时返回 fallback。
    """
    return fallback if specific is None else specific


def run_env(cfg: Config, extra: dict[str, str]) -> dict[str, str]:
    """构造运行期环境变量：进程环境 + ``[run].env`` + 本检查的 ``env``。

    Args:
        cfg (Config): 完整配置对象。
        extra (dict[str, str]): 本检查追加的环境变量。

    Returns:
        dict[str, str]: 合并后的环境变量。
    """
    env = host.merge_env(os.environ, cfg.run.env)
    return host.merge_env(env, extra)


def select_hooks(spec: LifecycleConfig, cfg: Config,
                 enabled: bool = True) -> tuple[list[str], list[str], list[str]]:
    """返回本检查要执行的 stop、pre、post 钩子。

    本段的钩子列表非空时覆盖 ``[run]``；为空时继承 ``[run]``。

    Args:
        spec (LifecycleConfig): ASan 或 Valgrind 的配置段。
        cfg (Config): 完整配置对象。
        enabled (bool): 为 False 时返回空钩子（多 target 模式不跑钩子）。

    Returns:
        tuple[list[str], list[str], list[str]]: stop、pre、post 三组命令。
    """
    if not enabled:
        return [], [], []
    return (list(spec.stop or cfg.run.stop),
            list(spec.pre or cfg.run.pre),
            list(spec.post or cfg.run.post))


def target_report_path(report: Path, target_name: str) -> Path:
    """返回多 target 模式下单个 target 的报告路径。

    Args:
        report (Path): 汇总报告路径。
        target_name (str): target 名。

    Returns:
        Path: 形如 ``asan-<target>.txt`` 的分报告路径。
    """
    return report.with_name(
        "{0}-{1}{2}".format(
            report.stem, _safe_target(target_name), report.suffix))


def _run_hooks(hooks: Iterable[str], cwd: Path, env: dict[str, str],
               log_path: Path, timeout: int) -> list[str]:
    """按顺序执行一组 shell hook。

    Args:
        hooks (Iterable[str]): shell 命令列表。
        cwd (Path): 工作目录。
        env (dict[str, str]): 环境变量。
        log_path (Path): 日志文件路径。
        timeout (int): 单条 hook 的超时秒数。

    Returns:
        list[str]: 失败的 hook 说明；全部成功时为空列表。
    """
    failures = []
    for hook in hooks:
        if not hook.strip():
            continue
        result = run_shell_command(hook, cwd=cwd, env=env,
                                   timeout=timeout, log_path=log_path)
        if not result.ok:
            failures.append("{0} (exit {1})".format(hook, result.returncode))
    return failures


def _terminate(proc: subprocess.Popen, timeout: int) -> None:
    """结束被测进程及其子进程。

    GUI 程序常会再拉起子进程；只 terminate 直接子进程会把它们留在后台。
    平台分叉收在 :mod:`cxx_tools.common.host`：POSIX 向独立进程组发信号，Windows
    用 ``taskkill /T /F`` 结束整棵进程树（Windows 没有 ``os.killpg``）。

    Args:
        proc (subprocess.Popen): 被测进程。
        timeout (int): 等待退出的秒数。
    """
    host.terminate_process_tree(proc, timeout)


def resolve_command(cfg: Config, override: list[str],
                    target: Path | None) -> list[str]:
    """解析 ASan/UBSan/Valgrind 要运行的目标命令。

    Args:
        cfg (Config): 完整配置对象。
        override (list[str]): 检查段自己的 ``command``；非空时覆盖 [run].command。
        target (Path | None): 构建产物路径；没有配置命令时运行它。

    Returns:
        list[str]: 实际运行命令，已追加 [run].args。

    Raises:
        BuildError: 既没有配置命令，构建产物也不存在。
    """
    command = override or cfg.run.command
    if command:
        return list(command) + list(cfg.run.args)
    if target is None or not target.is_file():
        raise BuildError("没有可运行的命令，也没有可执行文件")
    return [str(target)] + list(cfg.run.args)


def run_lifecycle(
    cfg: Config,
    command: list[str],
    env: dict[str, str],
    report: Path,
    timeout_sec: int,
    warmup_sec: int,
    stop_timeout_sec: int,
    hook_timeout_sec: int,
    stop_hooks: list[str],
    pre_hooks: list[str],
    post_hooks: list[str],
) -> CommandResult:
    """启动程序、执行 stop hook、等待退出。

    Args:
        cfg (Config): 项目配置。
        command (list[str]): 实际运行命令。
        env (dict[str, str]): 运行环境。
        report (Path): 报告路径，用于派生运行日志。
        timeout_sec (int): 等待退出超时。
        warmup_sec (int): 启动后等待时间。
        stop_timeout_sec (int): terminate 之后等待退出的时间，也是 stop hook 的超时。
        hook_timeout_sec (int): pre/post hook 的超时。这两类钩子与"等程序退出"
            无关，用 stop 等待时长去限制它们会让本该跑满的准备工作被提前掐断。
        stop_hooks (list[str]): 触发正常退出的 hook。
        pre_hooks (list[str]): 启动前 hook。
        post_hooks (list[str]): 退出后 hook。

    Returns:
        CommandResult: 程序退出结果；超时返回码为 124。

    Raises:
        BuildError: pre/stop hook 执行失败。post hook 失败只打印警告，不覆盖
            程序本身的结论。
    """
    ensure_dir(report.parent)
    log_path = report.with_name(report.stem + "-run.log")
    if log_path.exists():
        log_path.unlink()
    started = time.monotonic()
    proc = None
    try:
        failed = _run_hooks(
            pre_hooks, cfg.project.root, env, log_path, hook_timeout_sec)
        if failed:
            raise BuildError("pre hook 失败：" + ", ".join(failed))
        with report.with_name(report.stem + "-stdout.log").open(
                "w", encoding="utf-8") as out, \
             report.with_name(report.stem + "-stderr.log").open(
                "w", encoding="utf-8") as err:
            try:
                proc = subprocess.Popen(
                    command, cwd=str(cfg.project.root), env=env,
                    stdout=out, stderr=err, text=True,
                    **host.new_process_group_kwargs())
            except OSError as exc:
                # 机器上没装这个工具（或没有执行权限）：这不是"检查发现代码有
                # 问题"，而是这一项跑不起来。返回 127/126 交给上层判定，不要
                # 把 OSError 放出去——否则整条命令以 traceback 结束，连报告都不写。
                code = (EXIT_COMMAND_MISSING if exc.errno == errno.ENOENT
                        else EXIT_CANNOT_EXECUTE)
                return CommandResult(command, code, "",
                                     "cannot execute: %s" % exc,
                                     time.monotonic() - started)
            if warmup_sec > 0 and proc.poll() is None:
                time.sleep(warmup_sec)
            if stop_hooks and proc.poll() is None:
                failed = _run_hooks(
                    stop_hooks, cfg.project.root, env, log_path,
                    stop_timeout_sec)
                if failed:
                    raise BuildError(
                        "stop hook 失败：" + ", ".join(failed))
            try:
                proc.wait(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                _terminate(proc, stop_timeout_sec)
                return CommandResult(command, EXIT_TIMEOUT, "", "run timeout",
                                     time.monotonic() - started)
    finally:
        # 任何异常路径都要把子进程收掉：否则钩子报错后，被测程序会留在后台
        # 一直跑到超时，用户看不到任何提示。
        if proc is not None and proc.poll() is None:
            _terminate(proc, stop_timeout_sec)
        failed = _run_hooks(post_hooks, cfg.project.root, env, log_path,
                            hook_timeout_sec)
        if failed:
            # post hook 是收尾清理：失败记录下来，但不覆盖主流程结论。
            sys.stderr.write(
                "[warn] post hook 失败：{0}\n".format(", ".join(failed)))
    rc = proc.returncode if proc is not None else EXIT_COMMAND_MISSING
    return CommandResult(command, rc, "", "", time.monotonic() - started)


def run_program(
    cfg: Config,
    spec: LifecycleConfig,
    command: list[str],
    env: dict[str, str],
    report: Path,
    hooks_enabled: bool = True,
) -> CommandResult:
    """按检查段配置运行目标程序。

    超时继承 ``[run]``、钩子按检查段覆盖、多 target 模式不跑钩子——这些规则
    都收在这里，ASan/UBSan 与 Valgrind 只提供各自的命令、环境与报告路径，
    不再各自重复一遍生命周期参数。

    Args:
        cfg (Config): 完整配置对象。
        spec (LifecycleConfig): ASan 或 Valgrind 的配置段。
        command (list[str]): 实际运行命令。
        env (dict[str, str]): 运行环境。
        report (Path): 报告路径，用于派生运行日志。
        hooks_enabled (bool): 为 False 时不执行钩子（多 target 模式）。

    Returns:
        CommandResult: 程序退出结果；超时返回码为 124。

    Raises:
        BuildError: pre/stop 钩子执行失败。
    """
    stop_hooks, pre_hooks, post_hooks = select_hooks(spec, cfg, hooks_enabled)
    return run_lifecycle(
        cfg, command, env, report,
        pick(spec.timeout_sec, cfg.run.timeout_sec),
        pick(spec.warmup_sec, cfg.run.warmup_sec),
        cfg.run.stop_timeout_sec,
        cfg.run.timeout_sec,
        stop_hooks, pre_hooks, post_hooks,
    )


def _safe_target(name: str) -> str:
    """把 target 名转换为安全的报告文件名片段。"""
    return "".join(
        char if (char.isalnum() or char in "._-") else "_" for char in name)


def collect_target_sections(
    targets: list[str],
    report: Path,
    runner: Callable[[str, Path], tuple[CommandResult, Path, str, bool]],
    empty_text: str,
) -> tuple[list[str], list[str]]:
    """逐个 target 运行并生成报告分节。

    Args:
        targets (list[str]): target 名列表。
        report (Path): 汇总报告路径，用于派生每个 target 的分报告。
        runner (Callable): 运行单个 target 并返回
            ``(CommandResult, 产物路径, 报告详情, 是否有错误)``。
        empty_text (str): 该 target 没有报告详情时写入的占位文本。

    Returns:
        tuple[list[str], list[str]]: 分节文本列表与失败的 target 列表。
    """
    sections = []
    failed = []
    for target_name in targets:
        target_report = target_report_path(report, target_name)
        try:
            result, _target, details, bad = runner(target_name, target_report)
        except BuildError as exc:
            sections.append(
                "## {0}\n\n构建失败：{1}\n".format(target_name, exc))
            failed.append(target_name)
            continue
        sections.append("## {0}（退出码 {1}，错误：{2}）\n\n{3}\n".format(
            target_name, result.returncode, "有" if bad else "无",
            details or empty_text))
        if result.returncode != 0 or bad:
            failed.append(target_name)
    return sections, failed
