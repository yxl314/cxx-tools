# -*- coding: utf-8 -*-
"""命令行解析、流水线调度和结果汇总。"""

import argparse
import os
import sys
import time

from ..common import host
from ..common.cli import (DEFAULT_JOBS, add_config_argument,
                          add_jobs_argument, add_mode_arguments,
                          add_version_argument, run_main, validate_jobs,
                          validate_mode)
from .config import load_config
from .. import __version__
from ..common.errors import ConfigError
from .errors import StageError
from .hooks import run_post_hook
from .preflight import check_config, print_header, print_plan
from .stages import STAGE_NAMES, run_stage, skip_reason


def _parse_steps(value):
    """解析 --steps 参数。

    Args:
        value (str): 逗号分隔的阶段名。

    Returns:
        set: 选中的阶段名集合。

    Raises:
        ConfigError: 列表为空或包含未知阶段名。
    """
    requested = [item.strip() for item in value.split(",") if item.strip()]
    if not requested:
        raise ConfigError("--steps must not be empty")
    names = STAGE_NAMES
    unknown = [item for item in requested if item not in names]
    if unknown:
        raise ConfigError(
            'unknown step(s): {0} (choose from {1})'.format(
                ', '.join(unknown), ', '.join(names)))
    return set(requested)


def _print_summary(results, elapsed):
    """打印流水线阶段汇总。

    Args:
        results (list[tuple]): 每个阶段的 ``(阶段名, 状态, 耗时)``。
        elapsed (float): 流水线总耗时（秒）。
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
    if any(status in ("FAILED", "ERROR") for _name, status, _duration in results):
        print('[cxx-ci] FAILED in {0:.2f}s'.format(elapsed))
    else:
        print('[cxx-ci] passed in {0:.2f}s'.format(elapsed))


def _run(argv=None):
    """执行一次完整流水线并返回退出码（不含入口层收口）。

    Args:
        argv (list[str] | None): 可选参数列表；None 表示使用 ``sys.argv[1:]``。

    Returns:
        int: 0 成功，1 构建/测试失败，2 配置或用法错误。
    """
    parser = argparse.ArgumentParser(
        prog="cxx-ci",
        description="Clean/configure/build/test pipeline for C++ and Qt projects.")
    add_config_argument(
        parser, "ci.toml", "TOML config file (default: ci.toml)")
    parser.add_argument(
        "--steps", default=",".join(STAGE_NAMES),
        help='comma separated steps (default: {0})'.format(','.join(STAGE_NAMES)))
    add_jobs_argument(
        parser, DEFAULT_JOBS,
        "parallel build/test jobs (default: %d; 0 uses the default)"
        % DEFAULT_JOBS)
    add_mode_arguments(
        parser,
        "validate configuration and required tools without building",
        "validate configuration and print the execution plan")
    add_version_argument(parser, "cxx-ci", __version__)
    args = parser.parse_args(argv)
    validate_jobs(parser, args.jobs)
    # 0 表示使用默认并行度，与 standardize 的 --jobs/配置 jobs 语义一致。
    jobs = args.jobs if args.jobs > 0 else DEFAULT_JOBS
    validate_mode(parser, args)
    config_path = args.config

    try:
        cfg = load_config(config_path)
        selected = _parse_steps(args.steps)
        # 正常执行、--check-config、--dry-run 都先做同一份只读预检：缺失的工具
        # 和非法路径属于"这份配置本身不能用"，无论从哪个入口进来都归退出码 2；
        # 也避免先 clean 掉构建目录、再报一个本可以在产生副作用前发现的问题。
        # 预检只问选中且不会被跳过的阶段，不会比实际执行更严。
        check_config(cfg, selected)
    except ConfigError as exc:
        print('[cxx-ci] error: {0}'.format(exc), file=sys.stderr)
        return 2

    if args.check_config:
        print('[cxx-ci] check-config: ok')
        return 0
    if args.dry_run:
        print_plan(cfg, selected, jobs)
        return 0

    # [env] 合并交给 host：Windows 变量名大小写不敏感，配置写 Path 时要
    # 覆盖已有的 PATH 而不是产生两个键。
    base_env = host.merge_env(dict(os.environ), cfg["env"])
    base_env["JOBS"] = str(jobs)

    print_header(cfg, jobs)

    results = []
    failed = False
    total_start = time.monotonic()

    for name in STAGE_NAMES:
        if name not in selected:
            results.append((name, "skipped", 0.0))
            continue
        if failed:
            results.append((name, "skipped (previous stage failed)", 0.0))
            continue
        reason = skip_reason(name, cfg)
        if reason is not None:
            results.append((name, "skipped ({0})".format(reason), 0.0))
            continue
        start = time.monotonic()
        try:
            ok = run_stage(name, cfg, base_env, jobs)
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
    # 它不替代任何构建/测试阶段，也不把已有的失败改写成成功。
    if cfg.get("hooks") is not None:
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
        int: 0 成功，1 构建/测试失败，2 配置或用法错误，130 用户中断。
    """
    return run_main(_run, argv, "[cxx-ci]")
