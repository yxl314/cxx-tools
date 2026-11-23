# -*- coding: utf-8 -*-
"""TOML 解析：把文件读成 model 里的对象。

取值的类型校验与范围校验都在这里完成；"这份配置能不能用"（路径是否存在、
工具是否可用）属于 validate.py，两者不重叠。

默认值只在 model.py 里定义，这里从默认实例取值：同一个默认值写两遍，迟早
会有一遍忘了改。允许的键集合从 dataclass 字段推导：新增一个配置字段时，
解析器和模型不会各自为政。各检查报告的默认文件名同样取自对应配置段的
``report`` 默认值（只与 ``[reports].dir`` 组合），解析器里不再写一遍文件名。
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from .. import toml_parser
from ..errors import ConfigError
from ..rules import (ASAN_CHECKS, COMPAT_RULES, DB_STALE_POLICIES,
                     TIDY_GROUPS, UBSAN_CHECKS, VALGRIND_CHECKS)
from .model import (AsanConfig, CompatConfig, Config, CpdConfig,
                    LifecycleConfig, ProjectConfig, ReportConfig, RunConfig,
                    TidyConfig, ToolsConfig, UbsanConfig, ValgrindConfig)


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

_VALGRIND_KEYS = _keys(ValgrindConfig)

_CPD_KEYS = _keys(CpdConfig)

_RUN_KEYS = _keys(RunConfig)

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
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def _report_path(base: Path, table: dict, reports_dir: Path,
                 filename: str, where: str) -> Path:
    """解析检查项报告路径。

    未显式配置时使用 ``[reports].dir`` 作为默认目录；显式配置的 ``report``
    仍然优先。这样 ``[reports].dir`` 是"默认报告目录"而不是只管 summary。

    Args:
        base (Path): 配置文件所在目录。
        table (dict): 对应配置段。
        reports_dir (Path): ``[reports].dir`` 解析后的绝对路径。
        filename (str): 默认报告文件名。
        where (str): 错误信息里的配置位置。

    Returns:
        Path: 报告路径。
    """
    explicit = _string(table, "report", "", where)
    if explicit:
        return _path(base, explicit)
    return reports_dir / filename


def _table(raw: dict, name: str) -> dict:
    """读取表并校验类型。

    Args:
        raw (dict): 根配置表。
        name (str): 表名。

    Returns:
        dict: 表内容。

    Raises:
        ConfigError: 配置值不是表。
    """
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError("{0} must be a table".format(name))
    return value


def _check_keys(table: dict, allowed: frozenset[str], where: str) -> None:
    """拒绝未知键。

    Args:
        table (dict): 待检查的表。
        allowed (frozenset[str]): 允许的键集合。
        where (str): 错误信息里的配置位置。

    Raises:
        ConfigError: 存在未知键。
    """
    for key in table:
        if key not in allowed:
            raise ConfigError("unknown key {0!r} in {1}".format(key, where))


def _string(table: dict, key: str, default: str, where: str,
            empty: bool = True) -> str:
    """读取字符串字段。

    Args:
        table (dict): 待读取的表。
        key (str): 键名。
        default (str): 键缺失时的默认值。
        where (str): 错误信息里的配置位置。
        empty (bool): 为 False 时拒绝空字符串。

    Returns:
        str: 配置值或默认值。

    Raises:
        ConfigError: 值不是字符串，或不允许为空却为空。
    """
    if key not in table:
        return default
    value = table[key]
    if not isinstance(value, str):
        raise ConfigError("{0}.{1} must be a string".format(where, key))
    if not empty and not value.strip():
        raise ConfigError("{0}.{1} must not be empty".format(where, key))
    return value


def _string_list(table: dict, key: str, default: list[str], where: str,
                 allow_empty: bool = True) -> list[str]:
    """读取字符串列表字段。

    Args:
        table (dict): 待读取的表。
        key (str): 键名。
        default (list[str]): 键缺失时的默认值。
        where (str): 错误信息里的配置位置。
        allow_empty (bool): 为 False 时拒绝空列表。

    Returns:
        list[str]: 配置值或默认值的副本。

    Raises:
        ConfigError: 值不是字符串列表、含空字符串，或被要求非空却为空。
    """
    if key not in table:
        return list(default)
    value = table[key]
    if not isinstance(value, list):
        raise ConfigError(
            "{0}.{1} must be a list of strings".format(where, key))
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ConfigError(
                "{0}.{1}[{2}] must be a string".format(where, key, index))
        if not item.strip():
            raise ConfigError(
                "{0}.{1}[{2}] must not be empty".format(where, key, index))
        result.append(item)
    if not allow_empty and not result:
        raise ConfigError("{0}.{1} must not be empty".format(where, key))
    return result


def _string_or_list(table: dict, key: str, default: list[str], where: str,
                    allow_empty: bool = True) -> list[str]:
    """读取字符串或字符串列表字段。

    Args:
        table (dict): 待读取的表。
        key (str): 键名。
        default (list[str]): 键缺失时的默认值。
        where (str): 错误信息里的配置位置。
        allow_empty (bool): 为 False 时拒绝空列表。

    Returns:
        list[str]: 统一成列表的配置值。

    Raises:
        ConfigError: 值既不是字符串也不是合法的字符串列表。
    """
    if key not in table:
        return list(default)
    value = table[key]
    if isinstance(value, str):
        if not value.strip():
            raise ConfigError("{0}.{1} must not be empty".format(where, key))
        return [value]
    return _string_list(table, key, default, where, allow_empty)


def _bool(table: dict, key: str, default: bool, where: str) -> bool:
    """读取布尔字段。

    Args:
        table (dict): 待读取的表。
        key (str): 键名。
        default (bool): 键缺失时的默认值。
        where (str): 错误信息里的配置位置。

    Returns:
        bool: 配置值或默认值。

    Raises:
        ConfigError: 值不是布尔。
    """
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError("{0}.{1} must be a boolean".format(where, key))
    return value


def _int_or_none(table: dict, key: str, where: str,
                 minimum: int | None = None) -> int | None:
    """读取可缺省的整数字段。

    None 表示"这一项没配，继承 [run] 的缺省值"——用 0 当哨兵是不行的：
    0 本身可能是合法配置，且 int 与 None 混用时 or 链会把 0 当成没配。

    Args:
        table (dict): 待读取的 TOML 表。
        key (str): 键名。
        where (str): 错误信息里的配置位置。
        minimum (int | None): 允许的最小值；None 表示不校验。

    Returns:
        int | None: 配置值；未配置时为 None。

    Raises:
        ConfigError: 值不是整数或小于最小值。
    """
    if key not in table:
        return None
    value = table[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("{0}.{1} must be an integer".format(where, key))
    if minimum is not None and value < minimum:
        raise ConfigError(
            "{0}.{1} must be >= {2}".format(where, key, minimum))
    return value


def _int(table: dict, key: str, default: int, where: str,
         minimum: int | None = None) -> int:
    """读取整数字段并校验范围。

    Args:
        table (dict): 待读取的表。
        key (str): 键名。
        default (int): 键缺失时的默认值。
        where (str): 错误信息里的配置位置。
        minimum (int | None): 允许的最小值；None 表示不校验。

    Returns:
        int: 配置值或默认值。

    Raises:
        ConfigError: 值不是整数或小于最小值。
    """
    if key not in table:
        return default
    return _int_or_none(table, key, where, minimum=minimum)


def _map_lists(table: dict, key: str, where: str) -> dict[str, list[str]]:
    """读取字符串到字符串列表的映射。

    Args:
        table (dict): 待读取的表。
        key (str): 键名。
        where (str): 错误信息里的配置位置。

    Returns:
        dict[str, list[str]]: 映射内容。

    Raises:
        ConfigError: 结构或元素类型不合法。
    """
    value = table.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError("{0}.{1} must be a table".format(where, key))
    result = {}
    for name, items in value.items():
        if not isinstance(name, str) or not isinstance(items, list):
            raise ConfigError(
                "{0}.{1} must map target names to argument lists".format(
                    where, key))
        args = []
        for index, item in enumerate(items):
            if not isinstance(item, str):
                raise ConfigError(
                    "{0}.{1}.{2}[{3}] must be a string".format(
                        where, key, name, index))
            args.append(item)
        result[name] = args
    return result


def _map(table: dict, key: str, where: str) -> dict[str, str]:
    """读取字符串映射字段。

    Args:
        table (dict): 待读取的表。
        key (str): 键名。
        where (str): 错误信息里的配置位置。

    Returns:
        dict[str, str]: 映射内容。

    Raises:
        ConfigError: 结构或元素类型不合法。
    """
    value = table.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError("{0}.{1} must be a table".format(where, key))
    result = {}
    for name, item in value.items():
        if not isinstance(name, str) or not isinstance(item, str):
            raise ConfigError(
                "{0}.{1} must map strings to strings".format(where, key))
        result[name] = item
    return result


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


def _project_file(table: dict, root: Path, build_system: str,
                  default: str) -> str:
    """解析构建系统入口文件名。

    Args:
        table (dict): ``[project]`` 表。
        root (Path): 项目根目录。
        build_system (str): ``cmake`` 或 ``qmake``。
        default (str): CMake 工程缺失该键时的默认入口文件名。

    Returns:
        str: 配置值，或按构建系统推导出的入口文件名。
    """
    configured = _string(table, "project_file", "", "project").strip()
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


def _project_config(raw: dict, base: Path) -> ProjectConfig:
    """解析 ``[project]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        ProjectConfig: 项目配置。

    Raises:
        ConfigError: 字段类型、范围或构建系统取值非法。
    """
    table = _table(raw, "project")
    _check_keys(table, _PROJECT_KEYS, "project")
    defaults = ProjectConfig()
    root = _path(base, _string(
        table, "root", str(defaults.root), "project", empty=False))
    build_system = _string(table, "build_system", "", "project").strip()
    if build_system and build_system not in ("cmake", "qmake"):
        raise ConfigError("project.build_system must be 'cmake' or 'qmake'")
    if not build_system:
        build_system = _detect_build_system(root)
    if "sources" in table:
        sources = _string_list(
            table, "sources", defaults.sources, "project", allow_empty=False)
    else:
        # 默认只扫 model 里声明的源码目录；它不存在时退回项目根（例如
        # 源码直接放在根目录的老项目），避免默认配置直接报路径不存在。
        sources = (list(defaults.sources) if (root / defaults.sources[0]).is_dir()
                   else ["."])
    configure_args = _string_list(
        table, "configure_args", defaults.configure_args, "project")
    for item in configure_args:
        if "cmake_export_compile_commands" in item.lower():
            # 编译数据库由工具自己在 configure 时导出；允许覆盖会让
            # "自动生成编译数据库"这条路径直接失效。
            raise ConfigError(
                "project.configure_args must not override "
                "CMAKE_EXPORT_COMPILE_COMMANDS: {0}".format(item))
    return ProjectConfig(
        name=_string(table, "name", defaults.name, "project", empty=False),
        root=root,
        sources=sources,
        excludes=_string_list(
            table, "excludes", defaults.excludes, "project"),
        build_system=build_system,
        project_file=_project_file(
            table, root, build_system, defaults.project_file),
        build_dir=_path(base, _string(
            table, "build_dir", str(defaults.build_dir), "project",
            empty=False)),
        target=_string(table, "target", defaults.target, "project"),
        qmake=_string(
            table, "qmake", defaults.qmake, "project", empty=False),
        configure_args=configure_args,
    )


def _compat_config(raw: dict, base: Path,
                    report_dir: Path) -> CompatConfig:
    """解析 ``[compat]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        CompatConfig: 兼容性检查配置。
    """
    table = _table(raw, "compat")
    _check_keys(table, _COMPAT_KEYS, "compat")
    defaults = CompatConfig()
    enabled = _bool(table, "enabled", defaults.enabled, "compat")
    rules = _string_list(table, "rules", defaults.rules, "compat")
    # 只校验启用中的检查：禁用的检查不该拦住其他检查（与路径校验同一策略）。
    # 被强制运行时（cxx-audit compat），空规则/未知规则由 run_compat 判失败。
    if enabled:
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
        report=_report_path(
            base, table, report_dir, defaults.report.name, "compat"),
    )


def _tidy_groups(table: dict, defaults: TidyConfig) -> dict[str, bool]:
    """解析 ``[tidy.groups]``。

    没有 groups 表时使用保守默认组；一旦显式写了 groups 表，只打开表中
    明确为 true 的组，未列出的组一律关闭。组内具体检查项由 rules.py 维护，
    这里不暴露逐项配置。

    Args:
        table (dict): ``[tidy]`` 表。
        defaults (TidyConfig): 默认配置。

    Returns:
        dict[str, bool]: 组名到开关的映射。

    Raises:
        ConfigError: groups 不是表、包含未知组或值不是布尔。
    """
    value = table.get("groups")
    if value is None:
        return dict(defaults.groups)
    if not isinstance(value, dict):
        raise ConfigError("tidy.groups must be a table")
    groups = {name: False for name in TIDY_GROUPS}
    for name, enabled in value.items():
        if name not in TIDY_GROUPS:
            raise ConfigError(
                "unknown tidy group {0!r}; choose from {1}".format(
                    name, ", ".join(TIDY_GROUPS)))
        if not isinstance(enabled, bool):
            raise ConfigError(
                "tidy.groups.{0} must be a boolean".format(name))
        groups[name] = enabled
    return groups


def _tidy_config(raw: dict, base: Path, report_dir: Path) -> TidyConfig:
    """解析 ``[tidy]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        TidyConfig: clang-tidy 配置。

    Raises:
        ConfigError: ``jobs`` 小于 1 或字段类型非法。
    """
    table = _table(raw, "tidy")
    _check_keys(table, _TIDY_KEYS, "tidy")
    defaults = TidyConfig()
    compile_commands = _string(table, "compile_commands", "", "tidy")
    enabled = _bool(table, "enabled", defaults.enabled, "tidy")
    groups = _tidy_groups(table, defaults)
    if enabled and not any(groups.values()):
        raise ConfigError("tidy.groups must enable at least one group")
    extra_args = _string_list(table, "extra_args", defaults.extra_args, "tidy")
    for item in extra_args:
        if item.startswith(("--config", "--checks", "--header-filter",
                            "-config", "-checks", "-header-filter")):
            # 检查集/头文件过滤由 groups 和 project.sources 生成；允许覆盖
            # 会让报告里的"实际配置"和真正执行的检查不一致。
            raise ConfigError(
                "tidy.extra_args must not override "
                "--config/--checks/--header-filter: {0}".format(item))
    db_stale_policy = _string(
        table, "db_stale_policy", defaults.db_stale_policy, "tidy",
        empty=False)
    if db_stale_policy not in DB_STALE_POLICIES:
        raise ConfigError(
            "tidy.db_stale_policy must be one of: {0}".format(
                ", ".join(DB_STALE_POLICIES)))
    return TidyConfig(
        enabled=enabled,
        # 字符串=单个命令；数组=按序探测的候选列表（与 cxx_tools.ci 同名字段一致）。
        clang_tidy=_string_or_list(
            table, "clang_tidy", defaults.clang_tidy, "tidy",
            allow_empty=False),
        compile_commands=(
            _path(base, compile_commands) if compile_commands else None),
        extra_args=extra_args,
        jobs=_int(table, "jobs", defaults.jobs, "tidy", minimum=1),
        report=_report_path(
            base, table, report_dir, defaults.report.name, "tidy"),
        fail_on_warnings=_bool(
            table, "fail_on_warnings", defaults.fail_on_warnings, "tidy"),
        db_stale_policy=db_stale_policy,
        groups=groups,
    )


def _lifecycle_fields(table: dict, where: str,
                      defaults: LifecycleConfig) -> dict:
    """读取 ASan/UBSan 与 Valgrind 共有的生命周期字段。

    Args:
        table (dict): 对应配置段。
        where (str): 错误信息里的配置位置。
        defaults (LifecycleConfig): 该配置段的默认值。

    Returns:
        dict: 可直接展开给 dataclass 的字段字典。
    """
    return {
        "timeout_sec": _int_or_none(table, "timeout_sec", where, minimum=1),
        "warmup_sec": _int_or_none(table, "warmup_sec", where, minimum=0),
        "stop": _string_list(table, "stop", defaults.stop, where),
        "pre": _string_list(table, "pre", defaults.pre, where),
        "post": _string_list(table, "post", defaults.post, where),
        "command": _string_or_list(
            table, "command", defaults.command, where),
        "env": _map(table, "env", where),
    }


def _asan_config(raw: dict, base: Path, report_dir: Path) -> AsanConfig:
    """解析 ``[asan]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        AsanConfig: ASan 配置。
    """
    table = _table(raw, "asan")
    _check_keys(table, _ASAN_KEYS, "asan")
    defaults = AsanConfig()
    output = _string(table, "output", "", "asan")
    checks = _string_list(table, "checks", defaults.checks, "asan")
    # 枚举值即使检查被禁用也校验：asan 的执行路径不会忽略未知检查项，提前
    # 拒绝才能避免"强制运行时静默少查"。路径/工具可用性则按本次要运行的
    # 检查在预检阶段裁剪（见 config.validate 与 registry 的 validate）。
    unknown = sorted(set(checks) - ASAN_CHECKS)
    if unknown:
        raise ConfigError(
            "unknown asan check(s): {0}; choose from {1}".format(
                ", ".join(unknown), ", ".join(sorted(ASAN_CHECKS))))
    return AsanConfig(
        enabled=_bool(table, "enabled", defaults.enabled, "asan"),
        build_dir=_path(base, _string(
            table, "build_dir", str(defaults.build_dir), "asan", empty=False)),
        output=_path(base, output) if output else None,
        targets=_string_list(table, "targets", defaults.targets, "asan"),
        target_args=_map_lists(table, "target_args", "asan"),
        compiler=_string(
            table, "compiler", defaults.compiler, "asan", empty=False),
        cxxflags=_string_list(table, "cxxflags", defaults.cxxflags, "asan"),
        ldflags=_string_list(table, "ldflags", defaults.ldflags, "asan"),
        checks=checks,
        options=_map(table, "options", "asan"),
        report=_report_path(
            base, table, report_dir, defaults.report.name, "asan"),
        **_lifecycle_fields(table, "asan", defaults),
    )


def _ubsan_config(raw: dict, base: Path, report_dir: Path) -> UbsanConfig:
    """解析 ``[ubsan]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。
        report_dir (Path): ``[reports].dir`` 解析后的绝对路径。

    Returns:
        UbsanConfig: UBSan 配置。

    Raises:
        ConfigError: sanitizer 组未知或为空，或字段类型非法。
    """
    table = _table(raw, "ubsan")
    _check_keys(table, _UBSAN_KEYS, "ubsan")
    defaults = UbsanConfig()
    output = _string(table, "output", "", "ubsan")
    checks = _string_list(
        table, "checks", defaults.checks, "ubsan", allow_empty=False)
    unknown = sorted(set(checks) - UBSAN_CHECKS)
    if unknown:
        raise ConfigError(
            "unknown ubsan check(s): {0}; choose from {1}".format(
                ", ".join(unknown), ", ".join(sorted(UBSAN_CHECKS))))
    options = _map(table, "options", "ubsan")
    if "log_path" in options:
        # 工具从运行期 stderr 收诊断；允许覆盖 log_path 会让恢复模式的
        # 日志写到别处，检查读到空日志后误判通过。
        raise ConfigError(
            "ubsan.options.log_path is controlled by cxx-audit")
    return UbsanConfig(
        enabled=_bool(table, "enabled", defaults.enabled, "ubsan"),
        build_dir=_path(base, _string(
            table, "build_dir", str(defaults.build_dir), "ubsan",
            empty=False)),
        output=_path(base, output) if output else None,
        targets=_string_list(table, "targets", defaults.targets, "ubsan"),
        target_args=_map_lists(table, "target_args", "ubsan"),
        compiler=_string(
            table, "compiler", defaults.compiler, "ubsan", empty=False),
        cxxflags=_string_list(table, "cxxflags", defaults.cxxflags, "ubsan"),
        ldflags=_string_list(table, "ldflags", defaults.ldflags, "ubsan"),
        checks=checks,
        options=options,
        report=_report_path(
            base, table, report_dir, defaults.report.name, "ubsan"),
        **_lifecycle_fields(table, "ubsan", defaults),
    )


def _valgrind_config(raw: dict, base: Path,
                         report_dir: Path) -> ValgrindConfig:
    """解析 ``[valgrind]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        ValgrindConfig: Valgrind 配置。

    Raises:
        ConfigError: 工具名不在允许范围内，或字段类型非法。
    """
    table = _table(raw, "valgrind")
    _check_keys(table, _VALGRIND_KEYS, "valgrind")
    defaults = ValgrindConfig()
    output = _string(table, "output", "", "valgrind")
    tool = _string(table, "tool", defaults.tool, "valgrind", empty=False)
    if tool not in ("memcheck", "helgrind", "drd"):
        raise ConfigError(
            "valgrind.tool must be one of: memcheck, helgrind, drd")
    checks = _string_list(table, "checks", defaults.checks, "valgrind")
    # 与 asan 同理：未知检查项在加载期拒绝，不留给执行期静默忽略。
    unknown = sorted(set(checks) - VALGRIND_CHECKS)
    if unknown:
        raise ConfigError(
            "unknown valgrind check(s): {0}; choose from {1}".format(
                ", ".join(unknown), ", ".join(sorted(VALGRIND_CHECKS))))
    extra_args = _string_list(
        table, "extra_args", defaults.extra_args, "valgrind")
    for item in extra_args:
        if item.startswith("--tool") or item.startswith("--log-file"):
            # 这两项由工具控制；允许覆盖会让报告/判定读到别处。
            raise ConfigError(
                "valgrind.extra_args must not override --tool or --log-file: "
                "{0}".format(item))
    return ValgrindConfig(
        enabled=_bool(table, "enabled", defaults.enabled, "valgrind"),
        build_dir=_path(base, _string(
            table, "build_dir", str(defaults.build_dir), "valgrind",
            empty=False)),
        output=_path(base, output) if output else None,
        targets=_string_list(
            table, "targets", defaults.targets, "valgrind"),
        target_args=_map_lists(table, "target_args", "valgrind"),
        compiler=_string(
            table, "compiler", defaults.compiler, "valgrind", empty=False),
        cxxflags=_string_list(
            table, "cxxflags", defaults.cxxflags, "valgrind"),
        tool=tool,
        checks=checks,
        extra_args=extra_args,
        report=_report_path(
            base, table, report_dir, defaults.report.name, "valgrind"),
        **_lifecycle_fields(table, "valgrind", defaults),
    )


def _cpd_config(raw: dict, base: Path, report_dir: Path) -> CpdConfig:
    """解析 ``[cpd]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        CpdConfig: CPD 配置。

    Raises:
        ConfigError: ``dirs`` 为空或 ``min_tokens`` 小于 1。
    """
    table = _table(raw, "cpd")
    _check_keys(table, _CPD_KEYS, "cpd")
    defaults = CpdConfig()
    return CpdConfig(
        enabled=_bool(table, "enabled", defaults.enabled, "cpd"),
        dirs=_string_list(
            table, "dirs", defaults.dirs, "cpd", allow_empty=False),
        excludes=_string_list(table, "excludes", defaults.excludes, "cpd"),
        min_tokens=_int(
            table, "min_tokens", defaults.min_tokens, "cpd", minimum=1),
        ignore_identifiers=_bool(
            table, "ignore_identifiers", defaults.ignore_identifiers, "cpd"),
        ignore_literals=_bool(
            table, "ignore_literals", defaults.ignore_literals, "cpd"),
        language=_string(
            table, "language", defaults.language, "cpd", empty=False),
        report=_report_path(
            base, table, report_dir, defaults.report.name, "cpd"),
    )


def _run_config(raw: dict) -> RunConfig:
    """解析 ``[run]`` 段。

    Args:
        raw (dict): 根配置表。

    Returns:
        RunConfig: 运行生命周期配置。

    Raises:
        ConfigError: 超时值小于允许的最小值。
    """
    table = _table(raw, "run")
    _check_keys(table, _RUN_KEYS, "run")
    defaults = RunConfig()
    return RunConfig(
        command=_string_or_list(table, "command", defaults.command, "run"),
        args=_string_list(table, "args", defaults.args, "run"),
        env=_map(table, "env", "run"),
        timeout_sec=_int(
            table, "timeout_sec", defaults.timeout_sec, "run", minimum=1),
        warmup_sec=_int(
            table, "warmup_sec", defaults.warmup_sec, "run", minimum=0),
        pre=_string_list(table, "pre", defaults.pre, "run"),
        post=_string_list(table, "post", defaults.post, "run"),
        stop=_string_list(table, "stop", defaults.stop, "run"),
        stop_timeout_sec=_int(
            table, "stop_timeout_sec", defaults.stop_timeout_sec, "run",
            minimum=1),
    )


def _tools_config(raw: dict) -> ToolsConfig:
    """解析 ``[tools]`` 段。

    Args:
        raw (dict): 根配置表。

    Returns:
        ToolsConfig: 外部工具覆盖配置。

    Raises:
        ConfigError: 字段类型非法或值为空。
    """
    table = _table(raw, "tools")
    _check_keys(table, _TOOLS_KEYS, "tools")
    defaults = ToolsConfig()
    return ToolsConfig(
        make=_string(table, "make", defaults.make, "tools", empty=False))


def _reports_config(raw: dict, base: Path) -> ReportConfig:
    """解析 ``[reports]`` 段。

    Args:
        raw (dict): 根配置表。
        base (Path): 配置文件所在目录。

    Returns:
        ReportConfig: 报告目录配置。
    """
    table = _table(raw, "reports")
    _check_keys(table, _REPORT_KEYS, "reports")
    defaults = ReportConfig()
    return ReportConfig(
        dir=_path(base, _string(
            table, "dir", str(defaults.dir), "reports", empty=False)))


def _check_target_combinations(project: ProjectConfig, asan: AsanConfig,
                               ubsan: UbsanConfig,
                               valgrind: ValgrindConfig) -> None:
    """校验多 target 配置的跨字段约束。

    Args:
        project (ProjectConfig): 项目配置。
        asan (AsanConfig): ASan 配置。
        ubsan (UbsanConfig): UBSan 配置。
        valgrind (ValgrindConfig): Valgrind 配置。

    Raises:
        ConfigError: target 重复、target_args 引用了未声明的 target，或在
            qmake 下配置了多个 target，或多 target 同时配置了 output。
    """
    for label, spec in (("asan", asan), ("ubsan", ubsan),
                        ("valgrind", valgrind)):
        if len(set(spec.targets)) != len(spec.targets):
            raise ConfigError(
                "{0}.targets contains duplicate target names".format(label))
        if spec.target_args:
            declared = set(spec.targets)
            if not declared and project.target:
                declared = {project.target}
            unknown = sorted(set(spec.target_args) - declared)
            if unknown:
                raise ConfigError(
                    "{0}.target_args contains unknown target(s): {1}".format(
                        label, ", ".join(unknown)))
        if len(spec.targets) > 1 and project.build_system == "qmake":
            raise ConfigError(
                "{0}.targets supports multiple targets only for CMake".format(
                    label))
        if len(spec.targets) > 1 and spec.output is not None:
            raise ConfigError(
                "{0}.output is only valid for a single target".format(label))


def load_config(path: str | Path) -> Config:
    """加载并校验 TOML 配置。

    Args:
        path (str | Path): TOML 配置文件路径。

    Returns:
        Config: 解析后的配置对象。

    Raises:
        FileNotFoundError: 配置文件不存在。
        toml_parser.TomlError: TOML 语法错误（含编码非法/BOM 处理失败）。
        ConfigError: 未知键、类型错误或非法范围。
    """
    cfg_path = Path(path).expanduser().resolve()
    if not cfg_path.is_file():
        raise FileNotFoundError(f"config not found: {cfg_path}")
    raw = toml_parser.load_file(cfg_path)
    base = cfg_path.parent

    _check_keys(raw, _TOP_KEYS, "config")
    reports = _reports_config(raw, base)
    project = _project_config(raw, base)
    asan = _asan_config(raw, base, reports.dir)
    ubsan = _ubsan_config(raw, base, reports.dir)
    valgrind = _valgrind_config(raw, base, reports.dir)
    _check_target_combinations(project, asan, ubsan, valgrind)
    return Config(
        path=cfg_path,
        project=project,
        compat=_compat_config(raw, base, reports.dir),
        tidy=_tidy_config(raw, base, reports.dir),
        asan=asan,
        ubsan=ubsan,
        valgrind=valgrind,
        cpd=_cpd_config(raw, base, reports.dir),
        run=_run_config(raw),
        tools=_tools_config(raw),
        reports=reports,
    )
