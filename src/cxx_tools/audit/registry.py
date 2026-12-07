# -*- coding: utf-8 -*-
"""检查器注册表。

每一种检查用一条 :class:`CheckSpec` 描述：怎么执行、需要哪些外部工具、
执行前要满足哪些前置条件。命令行选择、``all`` 的遍历、配置预检都只读这张
表——新增一种检查就是在 ``CHECKS`` 里加一条，不需要再去改 cli、preflight
和报告。

``run`` 一律返回 :class:`CheckResult`，因此 ``cli`` 可以循环遍历全部检查，
不必为某一个检查单写特判。
"""

from collections import namedtuple
from dataclasses import dataclass, field
from typing import Callable

from ..common.compile_db.constants import DB_FILENAME
from .build import describe_compile_db_problems
from .types import CheckResult
from .checks.builds import run_build_check, unsupported_reason
from .checks.compat import run_compat
from .checks.cpd import missing_tool as cpd_missing_tool, run_cpd
from .checks.testrun import (report_path as test_report_path,
                             run_test_check,
                             test_skip_reason,
                             unsupported_reason as test_unsupported_reason)
from .checks.tidy import (resolve_clang_tidy, run_tidy, tidy_checks,
                          tidy_header_filter)
from ..common.compile_db.generate import make_tool_name
from ..common.compile_db.database import validate_database
from .config.model import Config, build_section
from .config.validate import (check_artifact_file, check_build_dir,
                               check_write_file,
                              require_paths, require_project_file,
                              require_test_cwd, require_test_project,
                              require_test_report)
from ..common.test_config import DIRECT_TEST_FRAMEWORKS
from ..common.errors import ConfigError
from ..common.preflight import require_tool
from .toolchain import (require_build_env,
                        require_sanitizer_build_env)

# 一种外部工具的声明。
#
#   name     —— 可执行文件名或绝对路径
#   required —— True 表示缺了就报配置错误；False 表示缺了只是跳过这项检查
Tool = namedtuple("Tool", "name required")


@dataclass(frozen=True)
class CheckSpec:
    """一种检查。

    Attributes:
        name (str): 命令名，同时用于报告里的检查项名称。
        run (Callable[[Config], CheckResult]): 执行本项检查的函数。
        tools (Callable[[Config], list[Tool]]): 本项需要的外部工具。
        validate (Callable[[Config], None]): 本项特有的前置条件校验（路径、
            配置文件、编译数据库生成工具等）。
        describe (Callable[[Config], str]): dry-run 里显示的一行摘要。
        unsupported (Callable[[Config], str | None]): 本平台是否不支持这一项；
            返回跳过原因时预检不校验它的构建环境，运行时由检查自己返回
            SKIPPED。缺省表示所有平台都支持。
    """

    name: str
    run: Callable[[Config], CheckResult]
    tools: Callable[[Config], list[Tool]]
    # dry-run 里显示的一行摘要；每种检查都必须给出
    describe: Callable[[Config], str]
    validate: Callable[[Config], None] = field(default=lambda cfg: None)
    unsupported: Callable[[Config], str | None] = field(
        default=lambda cfg: None)


def _validate_tidy(cfg: Config) -> None:
    """校验 clang-tidy 需要的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: 源码路径、clang-tidy 候选、编译数据库路径或构建目录
            不可用，或缺少生成编译数据库所需的工具。
    """
    require_paths(cfg.project.root, cfg.project.sources, "source")
    # 报告路径与运行期写盘一致地校验（与 [test].report_* 相同口径）：坏路径
    # 必须在 --check-config 阶段就报配置错误，而不是运行时抛 OSError 退出 2。
    check_write_file(cfg.project.root, cfg.tidy.report, "tidy.report",
                     cfg.reports.dir)
    # clang-tidy 候选按序探测，全部不可用时错误列出所有已试候选。放在
    # 显式数据库分支之前：显式数据库只省掉"生成 DB"的工具，不省 clang-tidy。
    resolve_clang_tidy(cfg)
    if cfg.tidy.compile_commands is not None:
        path = cfg.tidy.compile_commands
        if not path.is_file():
            raise ConfigError("tidy.compile_commands not found: {0}".format(path))
        if path.name != DB_FILENAME:
            raise ConfigError(
                "tidy.compile_commands must be named compile_commands.json: "
                "{0}".format(path))
        # 显式数据库同样要先过健全性校验：坏数据库（编码损坏/条目文件或
        # -I 目录不存在）交给 clang-tidy 只会得到误导性的 "file not found"。
        problems = validate_database(path)
        if problems:
            raise ConfigError(describe_compile_db_problems(path, problems))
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
    require_tool(make_tool_name(cfg.tools.make), "make")
    # bear/compiledb 只是编译数据库的生成器之一：两者都不可用时运行期会
    # 回退到内置的 make -n 解析器，因此不能在这里把它们当成硬性前置条件。


def _validate_build(cfg: Config, section: str) -> None:
    """校验构建变体的前置条件。

    Args:
        cfg (Config): 完整配置对象。
        section (str): ``asan``、``ubsan`` 或 ``debug``。

    Raises:
        ConfigError: 入口文件、构建目录、target、编译器或构建工具不满足。
    """
    require_project_file(cfg)
    spec = build_section(cfg, section)
    check_build_dir(cfg.project.root, spec.build_dir,
                    section + ".build_dir")
    if spec.output is not None:
        # 复制目标必须是可写出的文件路径：output 指向已有目录时运行期会在
        # 复制阶段才失败，预检要提前给出配置错误。
        check_artifact_file(cfg.project.root, spec.output,
                            section + ".output")
    require_build_env(cfg, section)


def _validate_compat(cfg: Config) -> None:
    """校验 compat 检查的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: 源码路径不存在，或报告路径不可写出。
    """
    require_paths(cfg.project.root, cfg.project.sources, "source")
    check_write_file(cfg.project.root, cfg.compat.report,
                     "compat.report", cfg.reports.dir)


def _validate_cpd(cfg: Config) -> None:
    """校验 cpd 检查的前置条件。

    Args:
        cfg (Config): 完整配置对象。

    Raises:
        ConfigError: 待分析目录不存在，或报告路径不可写出。
    """
    require_paths(cfg.project.root, cfg.cpd.dirs, "cpd directory")
    check_write_file(cfg.project.root, cfg.cpd.report, "cpd.report",
                     cfg.reports.dir)


def _validate_test(cfg: Config, section: str) -> None:
    """校验测试变体的前置条件。

    没有 ``[test]``（或 framework=none）时直接返回：这两项检查运行时记
    SKIPPED，预检不能拿它们用不到的构建环境把整条命令拦成配置错误。

    Args:
        cfg (Config): 完整配置对象。
        section (str): ``asan`` 或 ``ubsan``。

    Raises:
        ConfigError: 测试工作目录、运行期报告路径、独立测试工程入口或构建
            环境不可用。
    """
    if test_skip_reason(cfg) is not None:
        return
    require_test_cwd(cfg)
    # 报告路径只校验本次要执行的那个变体：asan-test 不应被配错的
    # report_ubsan 拦成配置错误。
    require_test_report(cfg, section)
    spec = build_section(cfg, section)
    if cfg.test_project is not None:
        require_test_project(cfg)
        require_sanitizer_build_env(
            cfg, section, cfg.test_project.build_system)
        return
    require_project_file(cfg)
    check_build_dir(cfg.project.root, spec.build_dir, section + ".build_dir")
    require_sanitizer_build_env(cfg, section)


def _test_tools(cfg: Config) -> list[Tool]:
    """返回测试运行依赖的外部工具。

    ctest 框架才需要外部 ctest；qtest/gtest 的测试程序是构建产物，
    custom 的命令由用户自己保证可执行（可能是构建产物或项目脚本）。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        list[Tool]: 需要的工具；测试未启用时为空。
    """
    if test_skip_reason(cfg) is not None:
        return []
    if cfg.test.framework == "ctest":
        return [Tool(cfg.tools.ctest, True)]
    return []


def _describe_test(cfg: Config, section: str) -> str:
    """返回测试运行检查的计划摘要。

    Args:
        cfg (Config): 完整配置对象。
        section (str): ``asan`` 或 ``ubsan``。

    Returns:
        str: dry-run 显示的一行摘要；未配置/平台不支持时说明跳过原因。
    """
    reason = (test_skip_reason(cfg)
              or test_unsupported_reason(cfg, section))
    if reason is not None:
        return "跳过：{0}".format(reason)
    if cfg.test_project is not None:
        layout = "test_project({0})".format(cfg.test_project.build_system)
    else:
        layout = "main"
    if cfg.test.framework in DIRECT_TEST_FRAMEWORKS:
        detail = "executables=" + ",".join(cfg.test.executables)
    elif cfg.test.framework == "ctest":
        detail = "ctest=" + cfg.tools.ctest
    else:
        detail = "commands={0}".format(len(cfg.test.commands))
    return "framework={0} layout={1} {2} report={3}".format(
        cfg.test.framework, layout, detail,
        test_report_path(cfg, section))


def _describe_tidy(cfg: Config) -> str:
    """返回 tidy 的计划摘要（与报告一致：组、检查项、header filter）。"""
    groups = [name for name, enabled in cfg.tidy.groups.items() if enabled]
    # 显式数据库时运行期 -p 指向数据库所在目录，不是项目构建目录。
    # 自动生成数据库时仍会用 build_dir；清洗后的 clang-tidy-db 只在运行时
    # 才确定，dry-run 不冒充知道它。
    database_dir = (cfg.tidy.compile_commands.parent
                    if cfg.tidy.compile_commands is not None
                    else cfg.project.build_dir)
    return ("{0} -p {1} groups={2} checks={3} header_filter={4} "
            "db_stale_policy={5} cwd={6} report={7}").format(
                ",".join(cfg.tidy.clang_tidy), database_dir,
                ",".join(groups) or "（无）",
                ",".join(tidy_checks(cfg.tidy.groups)),
                tidy_header_filter(cfg.project.sources, cfg.project.root),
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


def _describe_build(cfg: Config, section: str) -> str:
    """返回构建变体的计划摘要（UBSan 额外列出 sanitizer 组）。"""
    spec = build_section(cfg, section)
    text = "build_dir={0} compiler={1}".format(spec.build_dir, spec.compiler)
    if section == "ubsan":
        text += " checks={0}".format(",".join(spec.checks))
    return text


def _describe_compat(cfg: Config) -> str:
    """返回 compat 的计划摘要。"""
    return "rules={0} report={1}".format(
        ",".join(cfg.compat.rules), cfg.compat.report)


CHECKS = (
    CheckSpec(
        name="compat",
        run=run_compat,
        tools=lambda cfg: [],
        describe=_describe_compat,
        validate=_validate_compat),
    CheckSpec(
        name="tidy",
        run=run_tidy,
        # clang-tidy 的存在性由 _validate_tidy 按候选列表统一探测（错误信息
        # 要列出所有已试候选，不能按单个 Tool 逐个 required 检查）。
        tools=lambda cfg: [],
        describe=_describe_tidy,
        validate=_validate_tidy),
    CheckSpec(
        name="cpd",
        run=run_cpd,
        # pmd 是可选依赖：没装就跳过这一项，而不是让整个门禁变红
        tools=_cpd_tools,
        describe=_describe_cpd,
        validate=_validate_cpd),
    CheckSpec(
        name="asan",
        run=lambda cfg: run_build_check(cfg, "asan"),
        tools=lambda cfg: [],
        describe=lambda cfg: _describe_build(cfg, "asan"),
        validate=lambda cfg: _validate_build(cfg, "asan"),
        unsupported=lambda cfg: unsupported_reason("asan")),
    CheckSpec(
        name="asan-test",
        run=lambda cfg: run_test_check(cfg, "asan"),
        tools=_test_tools,
        describe=lambda cfg: _describe_test(cfg, "asan"),
        validate=lambda cfg: _validate_test(cfg, "asan"),
        unsupported=lambda cfg: test_unsupported_reason(cfg, "asan")),
    CheckSpec(
        name="ubsan",
        run=lambda cfg: run_build_check(cfg, "ubsan"),
        tools=lambda cfg: [],
        describe=lambda cfg: _describe_build(cfg, "ubsan"),
        validate=lambda cfg: _validate_build(cfg, "ubsan"),
        unsupported=lambda cfg: unsupported_reason("ubsan")),
    CheckSpec(
        name="ubsan-test",
        run=lambda cfg: run_test_check(cfg, "ubsan"),
        tools=_test_tools,
        describe=lambda cfg: _describe_test(cfg, "ubsan"),
        validate=lambda cfg: _validate_test(cfg, "ubsan"),
        unsupported=lambda cfg: test_unsupported_reason(cfg, "ubsan")),
    CheckSpec(
        name="debug",
        run=lambda cfg: run_build_check(cfg, "debug"),
        tools=lambda cfg: [],
        describe=lambda cfg: _describe_build(cfg, "debug"),
        validate=lambda cfg: _validate_build(cfg, "debug")),
)


def select_checks(names: list[str] | str | None) -> list[CheckSpec]:
    """按名称选择检查，保持注册表顺序并去重。

    Args:
        names (list[str] | str | None): 检查名或名称列表；None 或空列表表示
            全部，``all`` 也表示全部。

    Returns:
        list[CheckSpec]: 选中的检查。
    """
    if not names:
        return list(CHECKS)
    if isinstance(names, str):
        names = [names]
    if "all" in names:
        return list(CHECKS)
    wanted = set(names)
    return [spec for spec in CHECKS if spec.name in wanted]
