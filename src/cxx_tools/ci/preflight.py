# -*- coding: utf-8 -*-
"""配置预检和 dry-run 计划输出。

两件事都只读 :data:`ci_tool.stages.STAGES`：预检问每个阶段"需要哪些工具"，
dry-run 问每个阶段"将要执行什么"。阶段自己回答，这里只消费结果。
"""

from ..common.preflight import require_tool
from .command import display_path
from ..common.errors import ConfigError
from .stages.registry import STAGES, select


def _need(name, label):
    """要求工具存在（文案与 Windows 候选提示由 common.preflight 统一）。

    Args:
        name (str): 工具名或绝对路径。
        label (str): 错误信息里的用途说明。

    Raises:
        ConfigError: 工具不存在或不可执行。
    """
    require_tool(name, label)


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

    路径和入口文件已由 :func:`ci_tool.config.load_config` 校验；这里只询问
    选中的、且没有被跳过的阶段需要什么工具——问一个根本不执行的阶段，只会
    让预检比实际运行更严。

    Args:
        cfg (dict): 完整配置。
        selected (set): 选中的阶段名。

    Raises:
        ConfigError: 所需工具缺失。
    """
    for stage in select(selected):
        if stage.skip_reason(cfg) is not None:
            continue
        for tool in stage.tools(cfg):
            _need(tool, "{0} tool".format(stage.name))


def print_plan(cfg, selected, jobs):
    """打印执行计划，不产生任何副作用。

    Args:
        cfg (dict): 完整配置。
        selected (set): 选中的阶段名。
        jobs (int): 并行度。
    """
    print_header(cfg, jobs, prefix="[dry-run]")

    for stage in STAGES:
        if stage.name not in selected:
            print("[dry-run] {0}: skipped".format(stage.name))
            continue
        reason = stage.skip_reason(cfg)
        if reason is not None:
            print("[dry-run] {0}: skipped ({1})".format(stage.name, reason))
            continue
        for line in stage.describe(cfg, jobs):
            print("[dry-run] {0}".format(line))

    hook = cfg.get("hooks")
    if hook is not None:
        print("[dry-run] hook post: {0}".format(" ".join(hook["post"])))
        print("[dry-run] hook timeout: {0}s".format(hook["timeout_sec"]))

    print("[dry-run] result: plan valid")
