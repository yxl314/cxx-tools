# -*- coding: utf-8 -*-
"""配置预检和 dry-run 计划输出。

预检只校验"本次命令真正会运行的检查"：检查项的前置条件（路径、工具、配置
文件）由注册表里各自的 ``validate``/``tools`` 提供，因此预检与运行时不会各按
一套规则判断。工具校验只有一份实现（:mod:`cxx_tools.audit.toolchain`）。
"""

from __future__ import annotations

from shutil import which

from .config.model import Config
from .config.validate import check_project_root
from ..common.errors import ConfigError
from ..common.preflight import require_tool
from .registry import CHECKS, enabled_checks


def _specs_for(cfg: Config, command: str) -> list:
    """返回该子命令要预检的检查。

    Args:
        cfg (Config): 已加载配置，用于判断哪些检查处于启用状态。
        command (str): 子命令名。

    Returns:
        list: :class:`CheckSpec` 列表；未知命令返回空表。
    """
    if command == "all":
        # all 的语义是“真的全部”：不读 enabled，预检全部注册检查。
        return list(CHECKS)
    if command == "enabled":
        # 只预检启用中的检查，与运行时选择保持一致。
        return enabled_checks(cfg)
    for spec in CHECKS:
        if spec.name == command:
            return [spec]
    return []


def check_config(cfg: Config, command: str,
                 validate_only: bool = False) -> None:
    """执行配置预检，失败时抛出 ConfigError。

    Args:
        cfg (Config): 已加载配置。
        command (str): ``all``、``enabled`` 或某个检查名。
        validate_only (bool): 只校验配置，不要求 ``enabled`` 至少有一个启用项。

    Raises:
        ConfigError: 没有启用的检查、路径不合法、必需工具缺失，或某项检查
            的前置条件不满足。
    """
    check_project_root(cfg)
    specs = _specs_for(cfg, command)
    if command == "enabled" and not specs and not validate_only:
        # 一个检查都没有启用时 enabled 什么都不会跑；静默返回 0 会让门禁
        # 显示"通过"却什么都没审，与零输入/空规则的失败语义不一致。
        raise ConfigError("no checks are enabled; nothing to run")
    for spec in specs:
        reason = spec.unsupported(cfg)
        if reason is not None:
            # 本平台不会执行这一项（运行时返回 SKIPPED），预检就不能再拿它
            # 本来用不到的构建环境把整条命令拦成退出 2。
            print("[note] {0} 在本平台将被跳过：{1}".format(spec.name, reason))
            continue
        skipped_by_tool = False
        for tool in spec.tools(cfg):
            if tool.required:
                require_tool(tool.name, "{0} tool".format(spec.name))
            elif which(tool.name) is None:
                print("[note] {0} not found: {1} will be skipped".format(
                    tool.name, spec.name))
                skipped_by_tool = True
        if skipped_by_tool:
            # 运行时会在读路径/建报告之前直接 SKIPPED；预检若继续校验
            # cpd.dirs 等路径，就会把一项确定不会执行的检查拦成配置错误。
            continue
        spec.validate(cfg)


def _print_check(label: str, detail: str) -> None:
    """打印一行 dry-run 计划。"""
    print("[dry-run] {0}: {1}".format(label, detail))


def print_plan(cfg: Config, command: str) -> None:
    """打印检查计划，不构建、不写报告。

    Args:
        cfg (Config): 已加载配置。
        command (str): ``all``、``enabled`` 或某个检查名。
    """
    print("[dry-run] project: {0}".format(cfg.project.name))
    print("[dry-run] root: {0}".format(cfg.project.root))
    print("[dry-run] build_system: {0}".format(cfg.project.build_system))
    print("[dry-run] build_dir: {0}".format(cfg.project.build_dir))
    for spec in _specs_for(cfg, command):
        reason = spec.unsupported(cfg)
        if reason is not None:
            _print_check(spec.name, "本平台不支持，将跳过（{0}）".format(reason))
            continue
        detail = spec.describe(cfg)
        if detail:
            _print_check(spec.name, detail)
