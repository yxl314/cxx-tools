# -*- coding: utf-8 -*-
"""配置预检和 dry-run 计划输出。

两件事都只读阶段模块：预检问每个阶段"需要哪些外部工具"，dry-run 问每个
阶段"将要执行什么"。阶段自己回答（:func:`tools_for_stage` /
:func:`describe_stage`），这里只消费结果。
"""

import os

from ..common import host
from ..common.test_config import DIRECT_TEST_FRAMEWORKS
from ..common.errors import ConfigError
from ..common.preflight import require_tool
from cxx_tools.common.paths import display_path
from .command import display_command
from .stages import (STAGE_NAMES, run_stage, skip_reason,
                     tools_for_stage)
from .steps import command_executable


def print_header(cfg, prefix="[cxx-ci]"):
    """打印项目、根目录、并行度和构建目录。

    正常执行与 dry-run 的头部信息相同，只有前缀不同；两处各写一遍会让字段
    顺序和取值迟早不一致。

    Args:
        cfg (dict): 完整配置。
        prefix (str): 每行前缀，例如 ``[cxx-ci]`` 或 ``[dry-run]``。
    """
    print('{0} project: {1}'.format(prefix, cfg["name"]))
    print('{0} root: {1}'.format(prefix, cfg["root"]))
    print('{0} jobs: {1}'.format(prefix, cfg["jobs"]))
    print('{0} build: {1} ({2})'.format(
        prefix, cfg["build_system"],
        display_path(cfg["build"], cfg["root"])))
    if cfg["test_project"] is not None:
        print('{0} tests: {1} ({2})'.format(
            prefix, cfg["test_project"]["build_system"],
            display_path(cfg["test_project"]["build_dir"], cfg["root"])))


def _check_argv_command(command, cwd, label):
    """校验 argv 中带路径分隔符的命令在当前 cwd 下确实可执行。

    ``command_executable`` 对带路径的命令返回 None（可能是 build 产物），
    但 build/hook/test 的用户命令不是产物，预检必须给出确定结论；否则
    ``--check-config`` 会显示 ok，而真实运行以 127/1 失败。
    """
    if isinstance(command, str) or not command:
        return
    executable = command[0]
    if not (os.path.isabs(executable) or os.sep in executable
            or (os.altsep and os.altsep in executable)):
        return
    path = executable if os.path.isabs(executable) else os.path.join(
        cwd, executable)
    if not (os.path.isfile(path) and host.is_executable(path)):
        raise ConfigError(
            "{0} command not executable: {1}".format(label, path))


def check_config(cfg):
    """执行配置预检，失败时抛出 ConfigError。

    路径和入口文件已由 :func:`cxx_tools.ci.config.load_config` 校验；这里
    询问全部阶段、跳过运行时也不会执行的阶段需要什么工具。

    Args:
        cfg (dict): 完整配置。

    Raises:
        ConfigError: 所需工具缺失。
    """
    log_dir = cfg["output"]["dir"]
    if os.path.exists(log_dir) and not os.path.isdir(log_dir):
        raise ConfigError(
            "output.dir is not a directory: {0}".format(log_dir))
    gate = cfg.get("gate")
    if gate is not None:
        for index, command in enumerate(gate["commands"], 1):
            executable = command_executable(command)
            if executable:
                require_tool(executable, "gate[{0}] tool".format(index))
            else:
                _check_argv_command(
                    command, cfg["root"], "gate[{0}]".format(index))
    test = cfg.get("test")
    if (test is not None
            and skip_reason("test", cfg) is None
            and test.get("cwd_explicit") and not os.path.isdir(test["cwd"])):
        raise ConfigError(
            "test.cwd is not a directory: {0}".format(test["cwd"]))
    hook = cfg.get("hooks")
    if hook is not None:
        executable = command_executable(hook["post"])
        if executable:
            require_tool(executable, "hook tool")
        else:
            _check_argv_command(hook["post"], cfg["root"], "hook")
    build_config = cfg.get("build_config") or {}
    if build_config.get("mode") == "command":
        _check_argv_command(build_config["command"], cfg["root"], "build")
    # test 已在上面取过一次并用于 test.cwd 检查，这里不要重复赋值：两处
    # 取值不同步时会让人以为检查的是不同的配置。
    if (test is not None
            and skip_reason("test", cfg) is None
            and test["framework"] == "custom"):
        for command in test["commands"]:
            _check_argv_command(command, test["cwd"], "test")
    for name in STAGE_NAMES:
        if skip_reason(name, cfg) is not None:
            continue
        for tool in tools_for_stage(name, cfg):
            require_tool(tool, "{0} tool".format(name))


def print_plan(cfg):
    """打印执行计划，不产生任何副作用。

    Args:
        cfg (dict): 完整配置。
    """
    print_header(cfg, prefix="[dry-run]")

    gate = cfg.get("gate")
    if gate is not None:
        total = len(gate["commands"])
        for index, command in enumerate(gate["commands"], 1):
            print("[dry-run] gate {0}/{1}: {2}".format(
                index, total, display_command(command)))
        print("[dry-run] gate timeout: {0}s".format(gate["timeout_sec"]))

    for name in STAGE_NAMES:
        reason = skip_reason(name, cfg)
        if reason is not None:
            print("[dry-run] {0}: skipped ({1})".format(name, reason))
            continue
        run_stage(name, cfg, {}, cfg["jobs"], dry_run=True)

    hook = cfg.get("hooks")
    if hook is not None:
        print("[dry-run] hook post: {0}".format(" ".join(hook["post"])))
        print("[dry-run] hook timeout: {0}s".format(hook["timeout_sec"]))

    test = cfg.get("test")
    if (test is not None
            and test["framework"] in DIRECT_TEST_FRAMEWORKS):
        print("[dry-run] test executable patterns: not verified until build")
    print("[dry-run] result: plan valid")
