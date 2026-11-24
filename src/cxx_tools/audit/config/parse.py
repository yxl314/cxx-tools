# -*- coding: utf-8 -*-
"""TOML 解析：把文件读成 model 里的对象。

取值的类型校验与范围校验都在这里完成；"这份配置能不能用"（路径是否存在、
工具是否可用）属于 validate.py，两者不重叠。

读取统一走 :mod:`cxx_tools.common.config`：``load_toml`` 负责读文件与统一
错误，``Reader`` 负责带位置的字段校验；这里不再维护字段读取 helper。

默认值只在 model.py 里定义，这里从默认实例取值：同一个默认值写两遍，迟早
会有一遍忘了改。允许的键集合从 dataclass 字段推导：新增一个配置字段时，
解析器和模型不会各自为政。各检查报告的默认文件名同样取自对应配置段的
``report`` 默认值（只与 ``[reports].dir`` 组合），解析器里不再写一遍文件名。
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from ...common import host
from ...common.config import Reader, load_toml
from ...common.errors import ConfigError
from ...common.paths import resolve as resolve_path
from ..rules import COMPAT_RULES, DB_STALE_POLICIES, TIDY_GROUPS, UBSAN_CHECKS
from .model import (AsanConfig, CompatConfig, Config, CpdConfig,
                    ProjectConfig, ReportConfig, TidyConfig, ToolsConfig,
                    UbsanConfig, DebugConfig)


def _keys(model: type) -> frozenset[str]:
    """返回数据类接受的配置键集合。

    Args:
        model (type): 配置数据类。

    Returns:
        frozenset[str]: 该数据类的全部字段名。
    """
    return frozenset(field.name for field in fields(model))


_TOP_KEYS = _keys(Config) - {"path"}

_PROJECT_KEYS = _keys(ProjectConfig)

_COMPAT_KEYS = _keys(CompatConfig)

_TIDY_KEYS = _keys(TidyConfig)

_ASAN_KEYS = _keys(AsanConfig)

_UBSAN_KEYS = _keys(UbsanConfig)

_DEBUG_KEYS = _keys(DebugConfig)

_CPD_KEYS = _keys(CpdConfig)

_TOOLS_KEYS = _keys(ToolsConfig)

_REPORT_KEYS = _keys(ReportConfig)


def _path(base: Path, value: str) -> Path:
    """把配置中的路径解析为绝对路径。

    Args:
        base (Path): 配置文件所在目录。
        value (str): 配置值；相对路径按 ``base`` 解析。

    Returns:
        Path: 绝对路径。
    """
    return Path(resolve_path(str(base), value))


def _report_path(base: Path, table: Reader, reports_dir: Path,
                 filename: str) -> Path:
    """解析检查项报告路径。

    未显式配置时使用 ``[reports].dir`` 作为默认目录；显式配置的 ``report``
    仍然优先。这样 ``[reports].dir`` 是"默认报告目录"而不是只管 summary。

    Args:
        base (Path): 配置文件所在目录。
        table (Reader): 对应配置段。
        reports_dir (Path): ``[reports].dir`` 解析后的绝对路径。
        filename (str): 默认报告文件名。

    Returns:
        Path: 报告路径。
    """
    explicit = table.string("report", "")
    if explicit:
        return _path(base, explicit)
    return reports_dir / filename


def _detect_build_system(root: Path) -> str:
    """按项目入口文件识别构建系统。

    两种入口同时存在时以 CMake 为准。

    Args:
        root (Path): 项目根目录。

    Returns:
        str: ``cmake`` 或 ``qmake``。
    """
    if (root / "CMakeLists.txt").is_file():
        return "cmake"
    if list(root.glob("*.pro")):
        return "qmake"
    return "cmake"


def _project_file(table: Reader, root: Path, build_system: str,
                  default: str) -> str:
    """解析构建系统入口文件名。

    Args:
        table (Reader): ``[project]`` 表。
        root (Path): 项目根目录。
        build_system (str): ``cmake`` 或 ``qmake``。
        default (str): CMake 工程缺失该键时的默认入口文件名。

    Returns:
        str: 配置值，或按构建系统推导出的入口文件名。
    """
    configured = table.string("project_file", "").strip()
    if configured:
        return configured
    if build_system == "qmake":
        pro_files = sorted(root.glob("*.pro"))
        if not pro_files:
            raise ConfigError(
                "project root has no .pro file; set project.project_file")
        if len(pro_files) > 1:
            raise ConfigError(
                "multiple .pro files found; set project.project_file: {0}".format(
                    ", ".join(path.name for path in pro_files)))
        return pro_files[0].name
    return default


def _project_config(root: Reader, base: Path) -> ProjectConfig:
    """解析 ``[project]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        ProjectConfig: 项目配置。

    Raises:
        ConfigError: 字段类型、范围或构建系统取值非法。
    """
    table = root.table("project")
    table.check_keys(_PROJECT_KEYS)
    defaults = ProjectConfig()
    project_root = _path(base, table.string(
        "root", str(defaults.root), empty=False))
    build_system = table.string("build_system", "").strip()
    if build_system and build_system not in ("cmake", "qmake"):
        raise ConfigError("project.build_system must be 'cmake' or 'qmake'")
    if not build_system:
        build_system = _detect_build_system(project_root)
    if table.has("sources"):
        sources = table.string_list(
            "sources", defaults.sources, allow_empty=False)
    else:
        # 默认只扫 model 里声明的源码目录；它不存在时退回项目根（例如
        # 源码直接放在根目录的老项目），避免默认配置直接报路径不存在。
        sources = (list(defaults.sources) if (
            project_root / defaults.sources[0]).is_dir() else ["."])
    configure_args = table.string_list(
        "configure_args", defaults.configure_args)
    for item in configure_args:
        if "cmake_export_compile_commands" in item.lower():
            # 编译数据库由工具自己在 configure 时导出；允许覆盖会让
            # "自动生成编译数据库"这条路径直接失效。
            raise ConfigError(
                "project.configure_args must not override "
                "CMAKE_EXPORT_COMPILE_COMMANDS: {0}".format(item))
    return ProjectConfig(
        name=table.string("name", defaults.name, empty=False),
        root=project_root,
        sources=sources,
        excludes=table.string_list("excludes", defaults.excludes),
        build_system=build_system,
        project_file=_project_file(
            table, project_root, build_system, defaults.project_file),
        build_dir=_path(base, table.string(
            "build_dir", str(defaults.build_dir), empty=False)),
        target=table.string("target", defaults.target),
        # Windows 上 qmake 的默认名并不总是 qmake（qmake6 等）；默认值
        # 必须和 ci/standardize/pkg 一样走平台探测，否则预检会找错命令。
        qmake=table.string("qmake", host.default_qmake(), empty=False),
        configure_args=configure_args,
        jobs=table.integer("jobs", defaults.jobs, minimum=1),
    )


def _compat_config(root: Reader, base: Path,
                   report_dir: Path) -> CompatConfig:
    """解析 ``[compat]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。
        report_dir (Path): ``[reports].dir`` 解析后的绝对路径。

    Returns:
        CompatConfig: 兼容性检查配置。
    """
    table = root.table("compat")
    table.check_keys(_COMPAT_KEYS)
    defaults = CompatConfig()
    enabled = table.boolean("enabled", defaults.enabled)
    rules = table.string_list("rules", defaults.rules)
    # 规则集合是配置本身的一部分：无论检查当前是否启用都必须合法。显式子
    # 命令会覆盖 enabled，若禁用时允许空/未知规则，同一份配置会在显式运行
    # 时变成“检查失败”（退出 1），而不是配置错误（退出 2）。
    if not rules:
        raise ConfigError("compat.rules must not be empty")
    unknown = sorted(set(rules) - set(COMPAT_RULES))
    if unknown:
        raise ConfigError(
            "unknown compat rule(s): {0}; choose from {1}".format(
                ", ".join(unknown), ", ".join(sorted(COMPAT_RULES))))
    return CompatConfig(
        enabled=enabled,
        rules=rules,
        report=_report_path(base, table, report_dir, defaults.report.name),
    )


def _tidy_groups(table: Reader, defaults: TidyConfig) -> dict[str, bool]:
    """解析 ``[tidy.groups]``。

    没有 groups 表时使用保守默认组；一旦显式写了 groups 表，只打开表中
    明确为 true 的组，未列出的组一律关闭。组内具体检查项由 rules.py 维护，
    这里不暴露逐项配置。

    Args:
        table (Reader): ``[tidy]`` 表。
        defaults (TidyConfig): 默认配置。

    Returns:
        dict[str, bool]: 组名到开关的映射。

    Raises:
        ConfigError: groups 不是表、包含未知组或值不是布尔。
    """
    if not table.has("groups"):
        return dict(defaults.groups)
    groups_table = table.table("groups")
    groups = {name: False for name in TIDY_GROUPS}
    for name in groups_table.data:
        if name not in TIDY_GROUPS:
            raise ConfigError(
                "unknown tidy group {0!r}; choose from {1}".format(
                    name, ", ".join(TIDY_GROUPS)))
        groups[name] = groups_table.boolean(name, False)
    return groups


def _tidy_config(root: Reader, base: Path, report_dir: Path) -> TidyConfig:
    """解析 ``[tidy]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。
        report_dir (Path): ``[reports].dir`` 解析后的绝对路径。

    Returns:
        TidyConfig: clang-tidy 配置。

    Raises:
        ConfigError: 字段类型或取值范围非法。
    """
    table = root.table("tidy")
    table.check_keys(_TIDY_KEYS)
    defaults = TidyConfig()
    compile_commands = table.string("compile_commands", "")
    enabled = table.boolean("enabled", defaults.enabled)
    groups = _tidy_groups(table, defaults)
    if not any(groups.values()):
        raise ConfigError("tidy.groups must enable at least one group")
    extra_args = table.string_list("extra_args", defaults.extra_args)
    for item in extra_args:
        if item.startswith(("--config", "--checks", "--header-filter",
                            "-config", "-checks", "-header-filter")):
            # 检查集/头文件过滤由 groups 和 project.sources 生成；允许覆盖
            # 会让报告里的"实际配置"和真正执行的检查不一致。
            raise ConfigError(
                "tidy.extra_args must not override "
                "--config/--checks/--header-filter: {0}".format(item))
    db_stale_policy = table.string(
        "db_stale_policy", defaults.db_stale_policy, empty=False)
    if db_stale_policy not in DB_STALE_POLICIES:
        raise ConfigError(
            "tidy.db_stale_policy must be one of: {0}".format(
                ", ".join(DB_STALE_POLICIES)))
    return TidyConfig(
        enabled=enabled,
        # 字符串=单个命令；数组=按序探测的候选列表（与 cxx_tools.ci 同名字段一致）。
        clang_tidy=table.string_or_list(
            "clang_tidy", defaults.clang_tidy, allow_empty=False),
        compile_commands=(
            _path(base, compile_commands) if compile_commands else None),
        extra_args=extra_args,
        report=_report_path(base, table, report_dir, defaults.report.name),
        fail_on_warnings=table.boolean(
            "fail_on_warnings", defaults.fail_on_warnings),
        db_stale_policy=db_stale_policy,
        groups=groups,
    )


def _asan_config(root: Reader, base: Path) -> AsanConfig:
    """解析 ``[asan]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        AsanConfig: ASan 构建配置。
    """
    table = root.table("asan")
    table.check_keys(_ASAN_KEYS)
    defaults = AsanConfig()
    output = table.string("output", "")
    return AsanConfig(
        enabled=table.boolean("enabled", defaults.enabled),
        build_dir=_path(base, table.string(
            "build_dir", str(defaults.build_dir), empty=False)),
        output=_path(base, output) if output else None,
        compiler=table.string("compiler", defaults.compiler, empty=False),
        cxxflags=table.string_list("cxxflags", defaults.cxxflags),
        ldflags=table.string_list("ldflags", defaults.ldflags),
    )


def _ubsan_config(root: Reader, base: Path) -> UbsanConfig:
    """解析 ``[ubsan]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        UbsanConfig: UBSan 构建配置。

    Raises:
        ConfigError: sanitizer 组未知或为空。
    """
    table = root.table("ubsan")
    table.check_keys(_UBSAN_KEYS)
    defaults = UbsanConfig()
    output = table.string("output", "")
    checks = table.string_list(
        "checks", defaults.checks, allow_empty=False)
    unknown = sorted(set(checks) - UBSAN_CHECKS)
    if unknown:
        raise ConfigError(
            "unknown ubsan check(s): {0}; choose from {1}".format(
                ", ".join(unknown), ", ".join(sorted(UBSAN_CHECKS))))
    return UbsanConfig(
        enabled=table.boolean("enabled", defaults.enabled),
        build_dir=_path(base, table.string(
            "build_dir", str(defaults.build_dir), empty=False)),
        output=_path(base, output) if output else None,
        compiler=table.string("compiler", defaults.compiler, empty=False),
        cxxflags=table.string_list("cxxflags", defaults.cxxflags),
        ldflags=table.string_list("ldflags", defaults.ldflags),
        checks=checks,
    )


def _debug_config(root: Reader, base: Path) -> DebugConfig:
    """解析 ``[debug]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        DebugConfig: Debug 构建配置。
    """
    table = root.table("debug")
    table.check_keys(_DEBUG_KEYS)
    defaults = DebugConfig()
    output = table.string("output", "")
    return DebugConfig(
        enabled=table.boolean("enabled", defaults.enabled),
        build_dir=_path(base, table.string(
            "build_dir", str(defaults.build_dir), empty=False)),
        output=_path(base, output) if output else None,
        compiler=table.string("compiler", defaults.compiler, empty=False),
        cxxflags=table.string_list("cxxflags", defaults.cxxflags),
    )


def _cpd_config(root: Reader, base: Path, report_dir: Path) -> CpdConfig:
    """解析 ``[cpd]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。
        report_dir (Path): ``[reports].dir`` 解析后的绝对路径。

    Returns:
        CpdConfig: CPD 配置。

    Raises:
        ConfigError: ``dirs`` 为空或 ``min_tokens`` 小于 1。
    """
    table = root.table("cpd")
    table.check_keys(_CPD_KEYS)
    defaults = CpdConfig()
    return CpdConfig(
        enabled=table.boolean("enabled", defaults.enabled),
        dirs=table.string_list("dirs", defaults.dirs, allow_empty=False),
        excludes=table.string_list("excludes", defaults.excludes),
        min_tokens=table.integer(
            "min_tokens", defaults.min_tokens, minimum=1),
        ignore_identifiers=table.boolean(
            "ignore_identifiers", defaults.ignore_identifiers),
        ignore_literals=table.boolean(
            "ignore_literals", defaults.ignore_literals),
        language=table.string("language", defaults.language, empty=False),
        report=_report_path(base, table, report_dir, defaults.report.name),
    )


def _tools_config(root: Reader) -> ToolsConfig:
    """解析 ``[tools]`` 段。

    Args:
        root (Reader): 根配置表。

    Returns:
        ToolsConfig: 外部工具覆盖配置。

    Raises:
        ConfigError: 字段类型非法或值为空。
    """
    table = root.table("tools")
    table.check_keys(_TOOLS_KEYS)
    defaults = ToolsConfig()
    return ToolsConfig(
        make=table.string("make", defaults.make, empty=False))


def _reports_config(root: Reader, base: Path) -> ReportConfig:
    """解析 ``[reports]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        ReportConfig: 报告目录配置。
    """
    table = root.table("reports")
    table.check_keys(_REPORT_KEYS)
    defaults = ReportConfig()
    return ReportConfig(
        dir=_path(base, table.string(
            "dir", str(defaults.dir), empty=False)))


def load_config(path: str | Path) -> Config:
    """加载并校验 TOML 配置。

    Args:
        path (str | Path): TOML 配置文件路径。

    Returns:
        Config: 解析后的配置对象。

    Raises:
        ConfigError: 配置文件不存在、读不了、TOML 语法错误、未知键、类型
            错误或非法范围。
    """
    cfg_path = Path(path).expanduser().resolve()
    raw = load_toml(cfg_path)
    base = cfg_path.parent

    root = Reader(raw, "config")
    root.check_keys(_TOP_KEYS)
    reports = _reports_config(root, base)
    project = _project_config(root, base)
    asan = _asan_config(root, base)
    ubsan = _ubsan_config(root, base)
    debug = _debug_config(root, base)
    return Config(
        path=cfg_path,
        project=project,
        compat=_compat_config(root, base, reports.dir),
        tidy=_tidy_config(root, base, reports.dir),
        asan=asan,
        ubsan=ubsan,
        debug=debug,
        cpd=_cpd_config(root, base, reports.dir),
        tools=_tools_config(root),
        reports=reports,
    )
