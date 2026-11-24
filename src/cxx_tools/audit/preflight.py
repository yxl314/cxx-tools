# -*- coding: utf-8 -*-
"""配置预检和 dry-run 计划输出。

预检只校验"本次命令真正会运行的检查"：检查项的前置条件（路径、工具、配置
文件）由注册表里各自的 ``validate``/``tools`` 提供，``build`` 子命令的构建
环境也有同一份实现，因此预检与运行时不会各按一套规则判断。工具校验只有一份
实现（:mod:`cxx_tools.audit.toolchain`）。
"""

from __future__ import annotations

from shutil import which

from .config.model import Config
from .config.validate import (check_build_dir, check_project_root,
                              require_project_file)
from ..common.errors import ConfigError
from ..common.preflight import require_tool
from .registry import CHECKS, enabled_checks, find
from .toolchain import require_build_env


def _check_build_env(cfg: Config, kind: str | None) -> None:
    """校验 ``build`` 子命令的构建环境。

    ``debug`` 构建与 Valgrind 共用编译器与构建目录配置，因此按 Valgrind 的
    构建环境校验；``ubsan`` 与 ASan 一样使用自己的编译参数和构建目录。
    ``build`` 本身不运行被检查的程序，所以不要求机器上装了 valgrind；显式
    构建必须校验完整的构建环境。

    Args:
        cfg (Config): 已加载配置。
        kind (str | None): ``asan``、``ubsan`` 或 ``debug``。

    Raises:
        ConfigError: 未知 kind，或入口文件/构建目录/目标/编译器/构建工具不可用。
    """
    if kind == "asan":
        section, spec = "asan", cfg.asan
    elif kind == "ubsan":
        section, spec = "ubsan", cfg.ubsan
    elif kind == "debug":
        section, spec = "valgrind", cfg.valgrind
    else:
        raise ConfigError("unknown build kind: {0}".format(kind))
    if kind in ("asan", "ubsan"):
        # 本平台跑不了这类 sanitizer 时行检查会 SKIPPED；但显式
        # build --kind 是用户要求真的构建，不能静默跳过：给出明确错误并按
        # 配置错误退出 2。
        reason = find(kind).unsupported(cfg)
        if reason is not None:
            label = "UBSan" if kind == "ubsan" else "ASan"
            raise ConfigError(
                "本平台无法构建 {0} 版本：{1}".format(label, reason))
    require_project_file(cfg)
    check_build_dir(cfg.project.root, spec.build_dir, section + ".build_dir")
    require_build_env(cfg, section)


def _specs_for(cfg: Config, command: str) -> list:
    """返回该子命令要预检的检查。

    Args:
        cfg (Config): 已加载配置，用于判断哪些检查处于启用状态。
        command (str): 子命令名。

    Returns:
        list: :class:`CheckSpec` 列表；``build`` 返回空表（构建环境由
        :func:`_check_build_env` 单独校验）。
    """
    if command == "all":
        # 只预检启用中的检查：把它禁用掉的检查再拿去校验，等于用一份用户
        # 明确关掉的配置去拦路。
        return enabled_checks(cfg)
    for spec in CHECKS:
        if spec.name == command:
            return [spec]
    return []


def check_config(cfg: Config, command: str, kind: str | None = None,
                 validate_only: bool = False) -> None:
    """执行配置预检，失败时抛出 ConfigError。

    Args:
        cfg (Config): 已加载配置。
        command (str): ``all``、某个检查名或 ``build``。
        kind (str | None): ``build`` 子命令的 ``asan`` 或 ``debug``。
        validate_only (bool): 只校验配置，不要求 ``all`` 至少有一个启用项。

    Raises:
        ConfigError: 没有启用的检查、路径不合法、必需工具缺失，或某项检查
            的前置条件不满足。
    """
    check_project_root(cfg)
    specs = _specs_for(cfg, command)
    if command == "all" and not specs and not validate_only:
        # 一个检查都没有启用时 ``all`` 什么都不会跑；静默返回 0 会让门禁
        # 显示"通过"却什么都没审，与零输入/空规则的失败语义不一致。
        raise ConfigError("no checks are enabled; nothing to run")
    for spec in specs:
        reason = spec.unsupported(cfg)
        if reason is not None:
            # 本平台不会执行这一项（运行时返回 SKIPPED），预检就不能再拿它
            # 本来用不到的构建环境把整条命令拦成退出 2。
            print("[note] {0} 在本平台将被跳过：{1}".format(spec.name, reason))
            continue
        for tool in spec.tools(cfg):
            if tool.required:
                require_tool(tool.name, "{0} tool".format(spec.name))
            elif which(tool.name) is None:
                print("[note] {0} not found: {1} will be skipped".format(
                    tool.name, spec.name))
        spec.validate(cfg)
    if command == "build":
        _check_build_env(cfg, kind)


def _print_check(label: str, detail: str) -> None:
    """打印一行 dry-run 计划。"""
    print("[dry-run] {0}: {1}".format(label, detail))


def print_plan(cfg: Config, command: str, kind: str | None = None) -> None:
    """打印检查计划，不构建、不写报告。

    Args:
        cfg (Config): 已加载配置。
        command (str): ``all``、某个检查名或 ``build``。
        kind (str | None): ``build`` 子命令的 ``asan`` 或 ``debug``。

    Raises:
        ConfigError: ``build`` 的目标或构建工具不可用。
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
    if command == "build":
        config_kind = "valgrind" if kind == "debug" else kind
        section = getattr(cfg, config_kind, None)
        if section is not None:
            _print_check("build", (
                "kind={0} target={1} compiler={2} build_dir={3} output={4}"
            ).format(kind, cfg.project.target, section.compiler,
                     section.build_dir, section.output or ""))
        _check_build_env(cfg, kind)
