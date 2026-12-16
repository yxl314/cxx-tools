# -*- coding: utf-8 -*-
"""TOML 解析：把文件读成 model 里的对象。

取值的类型校验与范围校验都在这里完成；"这份配置能不能用"（路径是否存在、
工具是否可用）属于 validate.py，两者不重叠。

读取统一走 :mod:`cxx_tools.common.config`：``load_toml`` 负责读文件与统一
错误，``Reader`` 负责带位置的字段校验；本模块只做配置段到模型的映射。

默认值只在 model.py 里定义（``[project].qmake`` 例外：按平台探测实际命令名），
这里从默认实例取值：同一个默认值写两遍，迟早会有一遍忘了改。允许的键集合从
dataclass 字段推导：新增一个配置字段时，解析器和模型不会各自为政。各检查报告
的默认文件名同样取自对应配置段的默认实例（只与 ``[reports].dir`` 组合），
文件名没有第二份；``[test]`` 的 ``report_asan``/``report_ubsan`` 也走同一条
规则。
"""

import os
from dataclasses import fields
from pathlib import Path

from ...common import host
from ...common.config import Reader, load_toml
from ...common.errors import ConfigError
from ...common.paths import resolve
from ...common.buildtools import BUILD_SYSTEMS
from ...common.test_config import parse_test_section
from ...common.test_project import pro_files
from ..rules import (COMPAT_RULES, DB_STALE_POLICIES, TIDY_GROUPS,
                     UBSAN_CHECKS)
from .validate import check_unique_write_targets
from .model import (AsanConfig, CompatConfig, Config, CpdConfig,
                    ProjectConfig, ReportConfig, TestConfig,
                    TestProjectConfig, TidyConfig, ToolsConfig,
                    UbsanConfig, DebugConfig, default_asan_cxxflags)


def _keys(model: type) -> frozenset[str]:
    """返回数据类接受的配置键集合。

    Args:
        model (type): 配置数据类。

    Returns:
        frozenset[str]: 该数据类的全部字段名。
    """
    return frozenset(field.name for field in fields(model))


# config_path 是运行时由 load_config 写入的字段，不是用户可以写的键。
_TOP_KEYS = _keys(Config) - {"config_path"}

_PROJECT_KEYS = _keys(ProjectConfig)

_COMPAT_KEYS = _keys(CompatConfig)

_TIDY_KEYS = _keys(TidyConfig)

_ASAN_KEYS = _keys(AsanConfig)

_UBSAN_KEYS = _keys(UbsanConfig)

_DEBUG_KEYS = _keys(DebugConfig)

_CPD_KEYS = _keys(CpdConfig)

_TOOLS_KEYS = _keys(ToolsConfig)

_REPORT_KEYS = _keys(ReportConfig)

# configured 由"是否出现 [test] 段"推导，不是用户可写的键。
_TEST_KEYS = _keys(TestConfig) - {"configured"}

_TEST_PROJECT_KEYS = _keys(TestProjectConfig)


def _path(base: Path, value: str) -> Path:
    """把配置中的路径解析为绝对路径。

    Args:
        base (Path): 解析基准目录。
        value (str): 配置值；相对路径按 ``base`` 解析。

    Returns:
        Path: 绝对路径。
    """
    return Path(resolve(str(base), value))


def _report_path(base: Path, table: Reader, reports_dir: Path,
                 filename: str, key: str = "report") -> Path:
    """解析检查项报告路径。

    未显式配置时使用 ``[reports].dir`` 作为默认目录；显式配置的 ``key``
    仍然优先。这样 ``[reports].dir`` 是"默认报告目录"而不是只管 summary。
    ``[test]`` 的 ``report_asan``/``report_ubsan`` 复用同一套规则，只是键名
    不同。

    Args:
        base (Path): 项目根目录。
        table (Reader): 对应配置段。
        reports_dir (Path): ``[reports].dir`` 解析后的绝对路径。
        filename (str): 默认报告文件名。
        key (str): 配置段里的报告键名，缺省 ``report``。

    Returns:
        Path: 报告路径。
    """
    explicit = table.string(key, "")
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
    if pro_files(str(root)):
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
        projects = pro_files(str(root))
        if not projects:
            raise ConfigError(
                "project root has no .pro file; set project.project_file")
        if len(projects) > 1:
            raise ConfigError(
                "multiple .pro files found; set project.project_file: {0}".format(
                    ", ".join(os.path.basename(path) for path in projects)))
        return os.path.basename(projects[0])
    return default


def _project_config(root: Reader, base: Path) -> ProjectConfig:
    """解析 ``[project]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 配置文件所在目录，仅用于解析 ``project.root``。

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
    if build_system and build_system not in BUILD_SYSTEMS:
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
        build_dir=_path(project_root, table.string(
            "build_dir", str(defaults.build_dir), empty=False)),
        target=table.string("target", defaults.target),
        # Windows 上 qmake 的默认名并不总是 qmake（qmake6 等）；默认值
        # 必须和 ci/standardize/pkg 一样走平台探测，否则预检会找错命令。
        qmake=table.string("qmake", host.default_qmake(), empty=False),
        configure_args=configure_args,
        jobs=table.integer("jobs", defaults.jobs, minimum=1),
        timeout_sec=table.integer(
            "timeout_sec", defaults.timeout_sec, minimum=1),
    )


def _compat_config(root: Reader, base: Path,
                   report_dir: Path) -> CompatConfig:
    """解析 ``[compat]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。
        report_dir (Path): ``[reports].dir`` 解析后的绝对路径。

    Returns:
        CompatConfig: 兼容性检查配置。
    """
    table = root.table("compat")
    table.check_keys(_COMPAT_KEYS)
    defaults = CompatConfig()
    rules = table.string_list("rules", defaults.rules)
    # 规则集合是配置本身的一部分：允许空/未知规则会让同一份配置在运行时
    # 变成“检查失败”（退出 1），而不是配置错误（退出 2）。
    if not rules:
        raise ConfigError("compat.rules must not be empty")
    unknown = sorted(set(rules) - set(COMPAT_RULES))
    if unknown:
        raise ConfigError(
            "unknown compat rule(s): {0}; choose from {1}".format(
                ", ".join(unknown), ", ".join(sorted(COMPAT_RULES))))
    return CompatConfig(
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
        base (Path): 项目根目录。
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
                "--config/--config-file/--checks/--header-filter: {0}"
                .format(item))
        if item.startswith(("--fix", "-fix", "--export-fixes",
                            "-export-fixes")):
            # clang-tidy 的 --fix/--fix-errors/--fix-notes 与 --export-fixes
            # 会写盘（前者原地改源码）：audit 的 tidy 是只读检查，没有
            # staging/回滚机制，不能在用户不知情时修改工作树。
            raise ConfigError(
                "tidy.extra_args must not contain write-back arguments "
                "(--fix/--fix-errors/--fix-notes/--export-fixes): {0}; "
                "tidy 是只读检查，需要自动修复请用 cxx-standardize".format(
                    item))
    db_stale_policy = table.string(
        "db_stale_policy", defaults.db_stale_policy, empty=False)
    if db_stale_policy not in DB_STALE_POLICIES:
        raise ConfigError(
            "tidy.db_stale_policy must be one of: {0}".format(
                ", ".join(DB_STALE_POLICIES)))
    return TidyConfig(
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


def _build_options(table: Reader, base: Path, defaults) -> dict:
    """解析 ``[asan]``/``[ubsan]``/``[debug]`` 共有的构建字段。

    三个构建段只有 ``build_dir``/``output``/``compiler``/``cxxflags`` 是共有的，
    各段差异字段由调用方补充。默认值从各自的默认实例读取，避免同一个默认值
    在解析器里再写一遍。

    Args:
        table (Reader): 构建配置段。
        base (Path): 项目根目录。
        defaults (AsanConfig | UbsanConfig | DebugConfig): 该段的默认配置。

    Returns:
        dict: ``build_dir``、``output``、``compiler``、``cxxflags`` 四个字段。
    """
    output = table.string("output", "")
    return {
        "build_dir": _path(base, table.string(
            "build_dir", str(defaults.build_dir), empty=False)),
        "output": _path(base, output) if output else None,
        "compiler": table.string("compiler", defaults.compiler, empty=False),
        "cxxflags": table.string_list("cxxflags", defaults.cxxflags),
    }


def _asan_config(root: Reader, base: Path) -> AsanConfig:
    """解析 ``[asan]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。

    Returns:
        AsanConfig: ASan 构建配置。
    """
    table = root.table("asan")
    table.check_keys(_ASAN_KEYS)
    defaults = AsanConfig()
    options = _build_options(table, base, defaults)
    if not table.has("cxxflags"):
        # 默认 ASan 参数按编译器家族条件化：clang 系的 use-after-return 检测
        # 是 clang 专属参数，写到 g++/gcc 上会让 cmake 配置阶段直接失败。
        # 用户显式写出的 cxxflags 原样使用（预检会拦下 gcc + clang 专属参数）。
        options["cxxflags"] = default_asan_cxxflags(options["compiler"])
    return AsanConfig(
        ldflags=table.string_list("ldflags", defaults.ldflags),
        **options)


def _ubsan_config(root: Reader, base: Path) -> UbsanConfig:
    """解析 ``[ubsan]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。

    Returns:
        UbsanConfig: UBSan 构建配置。

    Raises:
        ConfigError: sanitizer 组未知或为空。
    """
    table = root.table("ubsan")
    table.check_keys(_UBSAN_KEYS)
    defaults = UbsanConfig()
    checks = table.string_list(
        "checks", defaults.checks, allow_empty=False)
    unknown = sorted(set(checks) - UBSAN_CHECKS)
    if unknown:
        raise ConfigError(
            "unknown ubsan check(s): {0}; choose from {1}".format(
                ", ".join(unknown), ", ".join(sorted(UBSAN_CHECKS))))
    return UbsanConfig(
        ldflags=table.string_list("ldflags", defaults.ldflags),
        checks=checks,
        **_build_options(table, base, defaults))


def _debug_config(root: Reader, base: Path) -> DebugConfig:
    """解析 ``[debug]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。

    Returns:
        DebugConfig: Debug 构建配置。
    """
    table = root.table("debug")
    table.check_keys(_DEBUG_KEYS)
    return DebugConfig(**_build_options(table, base, DebugConfig()))


def _cpd_config(root: Reader, base: Path, report_dir: Path) -> CpdConfig:
    """解析 ``[cpd]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。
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


def _test_project_file(source: Path,
                       build_system: str) -> Path | None:
    """推导独立测试工程的入口文件（绝对路径）。

    只做无副作用的推导：qmake 工程恰好有一个 ``*.pro`` 时取它；没有或不止
    一个时返回 None，由校验阶段给出"请显式配置 test_project.project_file"的
    明确错误。这样 ``load_config`` 不依赖测试工程目录当前是否存在（示例配置
    也能被加载）。``source`` 已相对项目根解析为绝对路径，因此这里推导出的
    入口文件也是绝对路径，与 cxx-ci/cxx-standardize 的 ``project_file`` 语义
    一致。

    Args:
        source (Path): 测试工程根目录（绝对路径）。
        build_system (str): ``cmake`` 或 ``qmake``。

    Returns:
        Path | None: 入口文件绝对路径；cmake 固定 ``<source>/CMakeLists.txt``，
        qmake 无法唯一确定时返回 None。
    """
    if build_system != "qmake":
        return source / "CMakeLists.txt"
    if not source.is_dir():
        return None
    projects = pro_files(str(source))
    if len(projects) == 1:
        return Path(projects[0])
    return None


def _test_config(root: Reader, base: Path,
                 report_dir: Path) -> TestConfig:
    """解析 ``[test]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。
        report_dir (Path): ``[reports].dir`` 解析后的绝对路径。

    Returns:
        TestConfig: 测试运行配置；没有 ``[test]`` 段时 ``configured=False``。

    Raises:
        ConfigError: 缺 framework、framework 未知，或该框架的字段组合非法。
    """
    defaults = TestConfig()
    default_asan = report_dir / defaults.report_asan.name
    default_ubsan = report_dir / defaults.report_ubsan.name
    if not root.has("test"):
        return TestConfig(report_asan=default_asan, report_ubsan=default_ubsan)
    table = root.table("test")
    table.check_keys(_TEST_KEYS)
    report_asan = _report_path(
        base, table, report_dir, defaults.report_asan.name, "report_asan")
    report_ubsan = _report_path(
        base, table, report_dir, defaults.report_ubsan.name, "report_ubsan")
    section = parse_test_section(table)
    cwd = _path(base, section.raw_cwd) if section.cwd_explicit else None
    return TestConfig(
        configured=True,
        framework=section.framework,
        executables=section.executables,
        args=section.args,
        commands=section.commands,
        cwd=cwd,
        env=section.env,
        report_asan=report_asan,
        report_ubsan=report_ubsan,
    )


def _test_project_config(root: Reader, base: Path, project: ProjectConfig,
                         test: TestConfig) -> TestProjectConfig | None:
    """解析 ``[test_project]`` 段（独立测试工程）。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。
        project (ProjectConfig): 已解析的主工程配置，用于继承 build_system。
        test (TestConfig): 已解析的测试配置。

    Returns:
        TestProjectConfig | None: 测试工程配置；没有该段时返回 None。

    Raises:
        ConfigError: 没有 ``[test]`` 却写了 ``[test_project]``、framework 为
            none，或字段类型/取值非法。
    """
    if not root.has("test_project"):
        return None
    if not test.configured:
        raise ConfigError("test_project requires a [test] section")
    if test.framework == "none":
        raise ConfigError("test_project is not valid for framework=none")
    table = root.table("test_project")
    table.check_keys(_TEST_PROJECT_KEYS)
    defaults = TestProjectConfig()
    raw_source = table.string("source_dir", str(defaults.source_dir)).strip()
    source = _path(base, raw_source or str(defaults.source_dir))
    build_system = table.string("build_system", "").strip()
    if build_system:
        if build_system not in BUILD_SYSTEMS:
            raise ConfigError(
                "test_project.build_system must be 'cmake' or 'qmake'")
    else:
        build_system = project.build_system
    raw_project_file = table.string("project_file", "").strip()
    # 与 project.project_file / cxx-ci / cxx-standardize 一致：显式值相对
    # 项目根解析（而不是相对 source_dir），解析后保存绝对路径。
    project_file = (_path(base, raw_project_file) if raw_project_file
                    else _test_project_file(source, build_system))
    return TestProjectConfig(
        source_dir=source,
        build_system=build_system,
        project_file=project_file,
        build_dir=_path(base, table.string(
            "build_dir", str(defaults.build_dir), empty=False)),
        configure_args=table.string_list(
            "configure_args", defaults.configure_args),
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
        make=table.string("make", defaults.make, empty=False),
        ctest=table.string("ctest", defaults.ctest, empty=False))


def _reports_config(root: Reader, base: Path) -> ReportConfig:
    """解析 ``[reports]`` 段。

    Args:
        root (Reader): 根配置表。
        base (Path): 项目根目录。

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
    project = _project_config(root, base)
    # project.root 是唯一相对配置文件目录解析的引导字段；其余路径统一
    # 相对项目根，配置放在哪里都不改变含义。
    root_dir = project.root
    reports = _reports_config(root, root_dir)
    test = _test_config(root, root_dir, reports.dir)
    cfg = Config(
        config_path=cfg_path,
        project=project,
        compat=_compat_config(root, root_dir, reports.dir),
        tidy=_tidy_config(root, root_dir, reports.dir),
        asan=_asan_config(root, root_dir),
        ubsan=_ubsan_config(root, root_dir),
        debug=_debug_config(root, root_dir),
        cpd=_cpd_config(root, root_dir, reports.dir),
        tools=_tools_config(root),
        reports=reports,
        test=test,
        test_project=_test_project_config(root, root_dir, project, test),
    )
    # 跨配置段的写盘目标一致性：同一路径被两个检查使用会在运行期静默
    # 互相覆盖，属于配置错误（与单段字段校验同层，加载期就拒绝）。
    check_unique_write_targets(cfg)
    return cfg
