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
from .registry import select_checks


def _specs_for(cfg: Config, names: list[str] | None) -> list:
    """返回本次要预检的检查。

    Args:
        cfg (Config): 已加载配置（保留参数以与运行期选择保持同一入口）。
        names (list[str] | None): 检查名列表；None/空/``all`` 表示全部。

    Returns:
        list: 按注册顺序排列的 :class:`CheckSpec` 列表。
    """
    return select_checks(names)


def check_config(cfg: Config, names: list[str] | None = None) -> None:
    """执行配置预检，失败时抛出 ConfigError。

    Args:
        cfg (Config): 已加载配置。
        names (list[str] | None): 要预检的检查名；None/空/``all`` 表示全部。

    Raises:
        ConfigError: 路径不合法、必需工具缺失，或某项检查的前置条件不满足。
    """
    check_project_root(cfg)
    specs = _specs_for(cfg, names)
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


def print_plan(cfg: Config, names: list[str] | None = None) -> None:
    """打印检查计划，不构建、不写报告。

    Args:
        cfg (Config): 已加载配置。
        names (list[str] | None): 要打印的检查名；None/空/``all`` 表示全部。
    """
    print("[dry-run] project: {0}".format(cfg.project.name))
    print("[dry-run] root: {0}".format(cfg.project.root))
    print("[dry-run] build_system: {0}".format(cfg.project.build_system))
    print("[dry-run] build_dir: {0}".format(cfg.project.build_dir))
    for spec in _specs_for(cfg, names):
        reason = spec.unsupported(cfg)
        if reason is not None:
            _print_check(spec.name, "本平台不支持，将跳过（{0}）".format(reason))
            continue
        detail = spec.describe(cfg)
        if detail:
            _print_check(spec.name, detail)
