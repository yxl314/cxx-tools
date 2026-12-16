# -*- coding: utf-8 -*-
"""命令行解析、流水线调度和结果汇总。"""

import argparse
import os
import sys
import time

from ..common import host
from ..common.cli import (add_config_argument, add_mode_arguments,
                          add_version_argument, run_main, validate_mode)
from .config import load_config
from .. import __version__
from ..common.errors import ConfigError
from .env import set_env
from .errors import StageError
from .gate import run_gate
from .hooks import run_post_hook
from .lock import LockError, project_lock
from .preflight import check_config, print_header, print_plan
from .stages import STAGE_NAMES, run_stage, skip_reason


def _print_summary(results, elapsed):
    """打印流水线阶段汇总。

    Args:
        results (list[tuple]): 每个阶段的 ``(阶段名, 状态, 耗时)``。
        elapsed (float): 流水线总耗时（秒）。

    Returns:
        None: 只负责输出汇总。
    """
    print("[cxx-ci] summary")
    for name, status, duration in results:
        if status == "ok":
            print('[cxx-ci]   {0:10} ok       {1:.2f}s'.format(name, duration))
        elif status in ("FAILED", "ERROR"):
            print('[cxx-ci]   {0:10} {1:8} {2:.2f}s'.format(name, status, duration))
        else:
            # status 里可能带跳过原因（"skipped (custom build)"），原样打出来：
            # 丢掉原因等于让读者去猜这个阶段为什么没跑
            print('[cxx-ci]   {0:10} {1}'.format(name, status))
    failed = any(status in ("FAILED", "ERROR")
                 for _name, status, _duration in results)
    skipped = sum(1 for name, status, _duration in results
                  if name in STAGE_NAMES and status.startswith("skipped"))
    if failed:
        print('[cxx-ci] FAILED in {0:.2f}s'.format(elapsed))
    elif skipped:
        print('[cxx-ci] passed with {0} skipped stage(s) in {1:.2f}s'
              .format(skipped, elapsed))
    else:
        print('[cxx-ci] passed in {0:.2f}s'.format(elapsed))


def _run(argv=None):
    """执行一次完整流水线并返回退出码（不含入口层收口）。

    Args:
        argv (list[str] | None): 可选参数列表；None 表示使用 ``sys.argv[1:]``。

    Returns:
        int: 0 成功，1 任一 gate/阶段/hook 失败，2 配置或用法错误。
    """
    parser = argparse.ArgumentParser(
        prog="cxx-ci",
        description="Clean/configure/build/test pipeline for C++ and Qt projects.")
    add_config_argument(
        parser, "ci.toml", "TOML config file (default: ci.toml)")
    add_mode_arguments(
        parser,
        "validate configuration and required tools without building",
        "validate configuration and print the execution plan")
    add_version_argument(parser, "cxx-ci", __version__)
    args = parser.parse_args(argv)
    validate_mode(parser, args)
    config_path = args.config

    lock = None
    try:
        cfg = load_config(config_path)
        # [env] 合并交给 host：Windows 变量名大小写不敏感，配置写 Path 时要
        # 覆盖已有的 PATH 而不是产生两个键。预检必须用同一份合并环境查工具，
        # 否则 --check-config 与真实执行会对 PATH 给出相反结论。
        base_env = host.merge_env(dict(os.environ), cfg["env"])
        # 正常执行、--check-config、--dry-run 都先做同一份只读预检：缺失的工具
        # 和非法路径属于"这份配置本身不能用"，无论从哪个入口进来都归退出码 2；
        # 也避免先 clean 掉构建目录、再报一个本可以在产生副作用前发现的问题。
        check_config(cfg, env=base_env)
    except ConfigError as exc:
        print('[cxx-ci] error: {0}'.format(exc), file=sys.stderr)
        return 2

    if args.check_config:
        print('[cxx-ci] check-config: ok')
        return 0
    if args.dry_run:
        print_plan(cfg)
        return 0

    # 同一项目的两个实例会共用 build_dir 与日志目录、互相破坏（CI3-8）：
    # 真实执行前先拿项目级锁，被占用时按"用法错误"退出 2 给出明确提示。
    try:
        lock = project_lock(cfg)
        if lock is not None:
            lock.acquire()
    except LockError as exc:
        print('[cxx-ci] error: {0}'.format(exc), file=sys.stderr)
        return 2

    try:
        return _execute_pipeline(cfg, base_env)
    finally:
        # 无论正常结束、阶段异常还是 Ctrl-C，都释放项目锁。
        if lock is not None:
            lock.release()


def _execute_pipeline(cfg, base_env):
    """按顺序执行 gate -> clean -> configure -> build -> test -> hook。

    Args:
        cfg (dict): 完整配置。
        base_env (dict): 已合并项目环境变量的基础环境。

    Returns:
        int: 0 全部阶段成功，1 任一 gate/阶段/hook 失败。
    """
    # Windows 上 [env] 写了 jobs 等大小写变体时，注入必须复用已有键名，
    # 否则子进程环境里会出现两个仅大小写不同的 JOBS。
    set_env(base_env, "JOBS", str(cfg["jobs"]))

    print_header(cfg)

    results = []
    failed = False
    total_start = time.monotonic()

    # 门禁是流水线的第一步：任一命令失败都不执行 clean/configure/build/test，
    # 也不执行 post hook。所有门禁命令都跑完，便于一次看到全部失败项。
    gate_ok = True
    gate = cfg.get("gate")
    if gate is not None:
        start = time.monotonic()
        gate_ok = run_gate(cfg, base_env)
        elapsed = time.monotonic() - start
        results.append(("gate", "ok" if gate_ok else "FAILED", elapsed))
        if not gate_ok:
            failed = True

    for name in STAGE_NAMES:
        if failed:
            results.append((name, "skipped (previous stage failed)", 0.0))
            continue
        reason = skip_reason(name, cfg)
        if reason is not None:
            results.append((name, "skipped ({0})".format(reason), 0.0))
            continue
        start = time.monotonic()
        try:
            ok = run_stage(name, cfg, base_env, cfg["jobs"])
        except StageError as exc:
            # 运行期失败：配置没错，是按它跑起来错了。退出码落在"构建/测试
            # 失败"那一档，免得 CI 把"构建没产出测试程序"当成配置问题去改配置。
            elapsed = time.monotonic() - start
            print('[{0}] error: {1}'.format(name, exc), file=sys.stderr)
            results.append((name, "ERROR", elapsed))
            failed = True
            continue
        elapsed = time.monotonic() - start
        results.append((name, "ok" if ok else "FAILED", elapsed))
        if not ok:
            failed = True

    # 项目扩展流水：只执行配置里的脚本 argv，脚本自己决定成功/失败策略；
    # 它不替代任何构建/测试阶段，也不把已有的失败改写成成功。门禁失败时
    # 流水线没有开始，post hook 也不执行。
    if cfg.get("hooks") is not None and gate_ok:
        start = time.monotonic()
        returncode = run_post_hook(cfg, base_env, failed)
        elapsed = time.monotonic() - start
        results.append(("hook:post", "ok" if returncode == 0 else "FAILED",
                        elapsed))
        if returncode != 0:
            failed = True

    elapsed = time.monotonic() - total_start
    _print_summary(results, elapsed)
    return 1 if failed else 0


def main(argv=None):
    """命令行入口，返回进程退出码。

    Windows stdio 与 Ctrl-C → 130 由 :func:`cxx_tools.common.cli.run_main`
    统一收口；``python -m cxx_tools.ci`` 与安装后的 ``cxx-ci`` 都走这个函数。

    Args:
        argv (list[str] | None): 可选参数列表；None 表示使用 ``sys.argv[1:]``。

    Returns:
        int: 0 成功，1 任一 gate/阶段/hook 失败，2 配置或用法错误，130 用户中断。
    """
    return run_main(_run, argv, "[cxx-ci]")
