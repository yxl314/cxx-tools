# -*- coding: utf-8 -*-
"""配置预检和 dry-run 计划输出。

两件事都只读阶段模块：预检问每个阶段"需要哪些外部工具"，dry-run 问每个
阶段"将要执行什么"。阶段自己回答（:func:`tools_for_stage` /
:func:`describe_stage`），这里只消费结果。
"""

import os

from ..common.errors import ConfigError
from ..common.preflight import require_tool
from cxx_tools.common.paths import display_path
from .stages import (STAGE_NAMES, run_stage, skip_reason,
                     tools_for_stage)
from .steps import command_executable


def print_header(cfg, jobs, prefix="[cxx-ci]"):
    """打印项目、根目录、并行度和构建目录。

    正常执行与 dry-run 的头部信息相同，只有前缀不同；两处各写一遍会让字段
    顺序和取值迟早不一致。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        prefix (str): 每行前缀，例如 ``[cxx-ci]`` 或 ``[dry-run]``。
    """
    print('{0} project: {1}'.format(prefix, cfg["name"]))
    print('{0} root: {1}'.format(prefix, cfg["root"]))
    print('{0} jobs: {1}'.format(prefix, jobs))
    print('{0} build: {1} ({2})'.format(
        prefix, cfg["build_system"],
        display_path(cfg["build"], cfg["root"])))
    if cfg["test_project"] is not None:
        print('{0} tests: {1} ({2})'.format(
            prefix, cfg["test_project"]["build_system"],
            display_path(cfg["test_project"]["build"], cfg["root"])))


def check_config(cfg, selected):
    """执行配置预检，失败时抛出 ConfigError。

    路径和入口文件已由 :func:`cxx_tools.ci.config.load_config` 校验；这里只
    询问选中的、且没有被跳过的阶段需要什么工具——问一个根本不执行的阶段，
    只会让预检比实际运行更严。

    Args:
        cfg (dict): 完整配置。
        selected (set): 选中的阶段名。

    Raises:
        ConfigError: 所需工具缺失。
    """
    log_dir = cfg["output"]["dir"]
    if os.path.exists(log_dir) and not os.path.isdir(log_dir):
        raise ConfigError(
            "output.dir is not a directory: {0}".format(log_dir))
    test = cfg.get("test")
    if (test is not None and "test" in selected
            and skip_reason("test", cfg) is None
            and test.get("cwd_explicit") and not os.path.isdir(test["cwd"])):
        raise ConfigError(
            "test.cwd is not a directory: {0}".format(test["cwd"]))
    hook = cfg.get("hooks")
    if hook is not None:
        executable = command_executable(hook["post"])
        if executable:
            require_tool(executable, "hook tool")
    for name in STAGE_NAMES:
        if name not in selected or skip_reason(name, cfg) is not None:
            continue
        for tool in tools_for_stage(name, cfg):
            require_tool(tool, "{0} tool".format(name))


def print_plan(cfg, selected, jobs):
    """打印执行计划，不产生任何副作用。

    Args:
        cfg (dict): 完整配置。
        selected (set): 选中的阶段名。
        jobs (int): 并行度。
    """
    print_header(cfg, jobs, prefix="[dry-run]")

    for name in STAGE_NAMES:
        if name not in selected:
            print("[dry-run] {0}: skipped".format(name))
            continue
        reason = skip_reason(name, cfg)
        if reason is not None:
            print("[dry-run] {0}: skipped ({1})".format(name, reason))
            continue
        run_stage(name, cfg, {}, jobs, dry_run=True)

    hook = cfg.get("hooks")
    if hook is not None:
        print("[dry-run] hook post: {0}".format(" ".join(hook["post"])))
        print("[dry-run] hook timeout: {0}s".format(hook["timeout_sec"]))

    print("[dry-run] result: plan valid")
