# -*- coding: utf-8 -*-
"""检查器注册表。

每一种检查用一条 :class:`CheckSpec` 描述：怎么判断启用、怎么执行、需要哪些
外部工具、执行前要满足哪些前置条件。命令行子命令、``all`` 的遍历、配置预检
都只读这张表——新增一种检查就是在 ``CHECKS`` 里加一条，不需要再去改 cli、
preflight 和报告。

``run`` 一律返回 :class:`CheckResult`，因此 ``cli`` 可以循环遍历全部检查，
不必为某一个检查单写特判。
"""

from __future__ import annotations

from collections import namedtuple
from dataclasses import dataclass, field
from typing import Callable

from .types import CheckResult
from .checks.asan import (run_asan,
                          unavailable_reason as asan_unavailable_reason)
from .checks.compat import run_compat
from .checks.cpd import missing_tool as cpd_missing_tool, run_cpd
from .checks.tidy import (resolve_clang_tidy, run_tidy, tidy_checks,
                          tidy_header_filter)
from .checks.ubsan import (run_ubsan,
                           unavailable_reason as ubsan_unavailable_reason)
from .checks.valgrind import (run_valgrind,
                              unavailable_reason as valgrind_unavailable_reason)
from ..common.compile_db import describe_db_problems, validate_database
from .config.model import Config
from .config.validate import (check_build_dir, require_paths,
                              require_project_file)
from ..common.errors import ConfigError
from ..common.process import which
from .toolchain import (make_executable, require_run_env, require_target,
                        require_tool)

# 一种外部工具的声明。
#
#   name     —— 可执行文件名或绝对路径
#   required —— True 表示缺了就报配置错误；False 表示缺了只是跳过这项检查
Tool = namedtuple("Tool", "name required")


@dataclass(frozen=True)
class CheckSpec:
    """一种检查。

    Attributes:
        name (str): 子命令名，同时用于报告里的检查项名称。
        enabled (Callable[[Config], bool]): 判断本项是否启用。
        run (Callable[[Config], CheckResult]): 执行本项检查的函数。
        tools (Callable[[Config], list[Tool]]): 本项需要的外部工具。
        validate (Callable[[Config], None]): 本项特有的前置条件校验（路径、
            配置文件、编译数据库生成工具等）。
        describe (Callable[[Config], str]): dry-run 里显示的一行摘要。
        unsupported (Callable[[Config], str | None]): 本平台是否不支持这一项；
            返回跳过原因时预检不再校验它的构建环境，运行时由检查自己返回
            SKIPPED。缺省表示所有平台都支持。
    """

    name: str
    enabled: Callable[[Config], bool]
    run: Callable[[Config], CheckResult]
    tools: Callable[[Config], list[Tool]]
    # dry-run 里显示的一行摘要；每种检查都必须给出
    describe: Callable[[Config], str]
    validate: Callable[[Config], None] = field(default=lambda cfg: None)
    unsupported: Callable[[Config], str | None] = field(
        default=lambda cfg: None)


def _validate_compat(cfg: Config) -> None:
    """校验兼容性检查需要的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: project.sources 里有路径不存在。
    """
    require_paths(cfg.project.root, cfg.project.sources, "source")


def _validate_tidy(cfg: Config) -> None:
    """校验 clang-tidy 需要的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: 源码路径、clang-tidy 候选、编译数据库路径或构建目录
            不可用，或缺少生成编译数据库所需的工具。
    """
    require_paths(cfg.project.root, cfg.project.sources, "source")
    # clang-tidy 候选按序探测，全部不可用时错误列出所有已试候选。放在
    # 显式数据库分支之前：显式数据库只省掉"生成 DB"的工具，不省 clang-tidy。
    resolve_clang_tidy(cfg)
    if cfg.tidy.compile_commands is not None:
        path = cfg.tidy.compile_commands
        if not path.is_file():
            raise ConfigError("tidy.compile_commands not found: {0}".format(path))
        if path.name != "compile_commands.json":
            raise ConfigError(
                "tidy.compile_commands must be named compile_commands.json: "
                "{0}".format(path))
        # 显式数据库同样要先过健全性校验：坏数据库（编码损坏/条目文件或
        # -I 目录不存在）交给 clang-tidy 只会得到误导性的 "file not found"。
        problems = validate_database(path)
        if problems:
            raise ConfigError(describe_db_problems(path, problems))
        # 显式编译数据库已经可用，不需要构建目录，也不需要再为生成它准备
        # cmake/qmake。
        return
    require_project_file(cfg)
    check_build_dir(cfg.project.root, cfg.project.build_dir,
                    "project.build_dir")
    if cfg.project.build_system == "cmake":
        require_tool("cmake", "tidy tool")
        return
    require_tool(cfg.project.qmake, "qmake")
    require_tool(make_executable(cfg), "make")
    # bear/compiledb 只是编译数据库的生成器之一：两者都不可用时运行期会
    # 回退到内置的 make -n 解析器，因此不能在这里把它们当成硬性前置条件。


def _validate_cpd(cfg: Config) -> None:
    """校验 CPD 需要的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: cpd.dirs 里有路径不存在。
    """
    require_paths(cfg.project.root, cfg.cpd.dirs, "cpd directory")


def _validate_asan(cfg: Config) -> None:
    """校验 ASan 的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: 目标、编译器、构建工具或构建目录不满足。
    """
    require_project_file(cfg)
    check_build_dir(cfg.project.root, cfg.asan.build_dir, "asan.build_dir")
    require_run_env(cfg, "asan", cfg.asan)


def _validate_ubsan(cfg: Config) -> None:
    """校验 UBSan 的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: 目标、编译器、构建工具或构建目录不满足。
    """
    require_project_file(cfg)
    check_build_dir(cfg.project.root, cfg.ubsan.build_dir, "ubsan.build_dir")
    require_run_env(cfg, "ubsan", cfg.ubsan)


def _validate_valgrind(cfg: Config) -> None:
    """校验 Valgrind 的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: 目标未配置、构建目录不满足；或 valgrind 可用但编译器/
            构建工具不满足。

    这里**不**要求机器上装了 valgrind：它在本注册表里是可选工具，缺了运行时
    会标成 SKIPPED。同理，valgrind 缺失时也不再要求编译器与构建工具——它们只有
    真正运行这一项时才用得到，否则预检会先提示"这一项将被跳过"，再以缺编译器
    退出 2，同一份配置得到相反结论。
    """
    require_project_file(cfg)
    check_build_dir(cfg.project.root, cfg.valgrind.build_dir,
                    "valgrind.build_dir")
    if which("valgrind") is None:
        require_target(cfg, "valgrind", cfg.valgrind)
        return
    require_run_env(cfg, "valgrind", cfg.valgrind)


def _describe_tidy(cfg: Config) -> str:
    """返回 tidy 的计划摘要（与报告一致：组、检查项、header filter）。"""
    groups = [name for name, enabled in cfg.tidy.groups.items() if enabled]
    return ("{0} -p {1} groups={2} checks={3} header_filter={4} "
            "db_stale_policy={5} cwd={6} report={7}").format(
                ",".join(cfg.tidy.clang_tidy), cfg.project.build_dir,
                ",".join(groups) or "（无）",
                ",".join(tidy_checks(cfg.tidy.groups)),
                tidy_header_filter(cfg.project.sources),
                cfg.tidy.db_stale_policy,
                cfg.project.root, cfg.tidy.report)


def _describe_cpd(cfg: Config) -> str:
    """返回 CPD 的计划摘要。"""
    return "pmd cpd dirs={0} cwd={1} report={2}".format(
        ",".join(cfg.cpd.dirs), cfg.project.root, cfg.cpd.report)


def _cpd_tools(cfg: Config) -> list[Tool]:
    """返回 CPD 依赖的外部工具。

    pmd 是可选项：缺了运行时标 SKIPPED。Windows 上官方 PMD 发行版的
    ``.bat``/``.cmd`` 启动器要求 ``java`` 在 PATH 中（不读 JAVA_HOME）；
    是否真的需要 java 由 :func:`cxx_tools.audit.checks.cpd.missing_tool` 判断，
    预检与运行期因此不会给出相反结论。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        list[Tool]: 可选工具列表。
    """
    tools = [Tool("pmd", False)]
    if cpd_missing_tool() == "java":
        tools.append(Tool("java", False))
    return tools


def _describe_asan(cfg: Config) -> str:
    """返回 ASan 的计划摘要。"""
    return "build_dir={0} compiler={1} targets={2} report={3}".format(
        cfg.asan.build_dir, cfg.asan.compiler,
        ",".join(cfg.asan.targets or [cfg.project.target]), cfg.asan.report)


def _describe_ubsan(cfg: Config) -> str:
    """返回 UBSan 的计划摘要。"""
    return ("build_dir={0} compiler={1} targets={2} checks={3} report={4}"
            .format(
                cfg.ubsan.build_dir, cfg.ubsan.compiler,
                ",".join(cfg.ubsan.targets or [cfg.project.target]),
                ",".join(cfg.ubsan.checks), cfg.ubsan.report))


def _describe_valgrind(cfg: Config) -> str:
    """返回 Valgrind 的计划摘要。"""
    return "build_dir={0} compiler={1} targets={2} report={3}".format(
        cfg.valgrind.build_dir, cfg.valgrind.compiler,
        ",".join(cfg.valgrind.targets or [cfg.project.target]),
        cfg.valgrind.report)


def _describe_compat(cfg: Config) -> str:
    """返回 compat 的计划摘要。"""
    return "rules={0} report={1}".format(
        ",".join(cfg.compat.rules), cfg.compat.report)


CHECKS = (
    CheckSpec(
        name="compat",
        enabled=lambda cfg: cfg.compat.enabled,
        run=run_compat,
        tools=lambda cfg: [],
        describe=_describe_compat,
        validate=_validate_compat),
    CheckSpec(
        name="tidy",
        enabled=lambda cfg: cfg.tidy.enabled,
        run=run_tidy,
        # clang-tidy 的存在性由 _validate_tidy 按候选列表统一探测（错误信息
        # 要列出所有已试候选，不能按单个 Tool 逐个 required 检查）。
        tools=lambda cfg: [],
        describe=_describe_tidy,
        validate=_validate_tidy),
    CheckSpec(
        name="cpd",
        enabled=lambda cfg: cfg.cpd.enabled,
        run=run_cpd,
        # pmd 是可选依赖：没装就跳过这一项，而不是让整个门禁变红
        tools=_cpd_tools,
        describe=_describe_cpd,
        validate=_validate_cpd),
    CheckSpec(
        name="asan",
        enabled=lambda cfg: cfg.asan.enabled,
        run=run_asan,
        tools=lambda cfg: [],
        describe=_describe_asan,
        validate=_validate_asan,
        unsupported=asan_unavailable_reason),
    CheckSpec(
        name="ubsan",
        enabled=lambda cfg: cfg.ubsan.enabled,
        run=run_ubsan,
        tools=lambda cfg: [],
        describe=_describe_ubsan,
        validate=_validate_ubsan,
        unsupported=ubsan_unavailable_reason),
    CheckSpec(
        name="valgrind",
        enabled=lambda cfg: cfg.valgrind.enabled,
        run=run_valgrind,
        tools=lambda cfg: [Tool("valgrind", False)],
        describe=_describe_valgrind,
        validate=_validate_valgrind,
        unsupported=valgrind_unavailable_reason),
)


def enabled_checks(cfg: Config) -> list[CheckSpec]:
    """返回配置里启用的检查。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        list[CheckSpec]: 按注册顺序排列的检查。
    """
    return [spec for spec in CHECKS if spec.enabled(cfg)]


def find(name: str) -> CheckSpec:
    """按名字查找检查。

    Args:
        name (str): 检查名。

    Returns:
        CheckSpec: 对应的检查。

    Raises:
        KeyError: 名字不在注册表里。
    """
    for spec in CHECKS:
        if spec.name == name:
            return spec
    raise KeyError(name)
