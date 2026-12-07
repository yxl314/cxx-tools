# -*- coding: utf-8 -*-
"""配置的领域模型：每个配置段一个 dataclass。

这里只有数据形状与默认值，不做解析——解析在 parse.py，校验在 validate.py。
"""

from dataclasses import dataclass, field
from pathlib import Path

from ...common.cli import DEFAULT_JOBS
from ..compilers import is_clang_family
from ..rules import DEFAULT_TIDY_GROUPS

# clang 系可用的 ASan 默认编译参数。use-after-return 检测是 clang 专属：
# g++/gcc 不认这个选项，cmake 配置阶段就会失败。默认参数因此按编译器家族
# 条件化（见 :func:`default_asan_cxxflags`），gcc 系只保留通用参数。
ASAN_COMMON_CXXFLAGS = (
    "-fsanitize=address", "-fno-omit-frame-pointer", "-g")

ASAN_CLANG_ONLY_CXXFLAGS = (
    "-fsanitize-address-use-after-return=always",)


def default_asan_cxxflags(compiler: str) -> list[str]:
    """按编译器家族返回 ``[asan].cxxflags`` 的默认值。

    clang 系保留更强的 use-after-return 检测；其它编译器（g++/gcc、未知
    编译器）只给通用参数，避免默认配置在 gcc 上必然失败。

    Args:
        compiler (str): ``[asan].compiler``。

    Returns:
        list[str]: 默认 ASan 编译参数。
    """
    flags = list(ASAN_COMMON_CXXFLAGS)
    if is_clang_family(compiler):
        flags[1:1] = list(ASAN_CLANG_ONLY_CXXFLAGS)
    return flags


@dataclass(frozen=True)
class ProjectConfig:
    """项目级配置。

    Attributes:
        name (str): 项目名。
        root (Path): 项目根目录。
        sources (list[str]): 扫描目录。
        excludes (list[str]): 排除目录。
        build_system (str): ``cmake`` 或 ``qmake``。
        project_file (str): 构建系统入口文件。
        build_dir (Path): compile_commands 构建目录。
        target (str): 目标可执行文件名。
        qmake (str): qmake 可执行文件。
        configure_args (list[str]): 自动生成 compile_commands.json 时追加到
            cmake/qmake configure 命令的参数；例如 qmake 上用
            ``["-after", "CONFIG-=precompile_header"]`` 关闭 PCH。只影响编译
            数据库生成，不影响 ASan/UBSan/Debug 的构建配置。
        jobs (int): 构建与 clang-tidy 共用的并行度；必须大于 0。
        timeout_sec (int): 构建/测试等外部命令的默认超时秒数（正整数）。
            超时的命令记失败并写报告，挂起的构建工具/测试不会让 audit
            永久阻塞。
    """

    name: str = "project"
    root: Path = Path(".")
    sources: list[str] = field(default_factory=lambda: ["src"])
    excludes: list[str] = field(default_factory=lambda: ["build", ".git"])
    build_system: str = "cmake"
    project_file: str = "CMakeLists.txt"
    build_dir: Path = Path("build/audit")
    target: str = ""
    qmake: str = "qmake"
    configure_args: list[str] = field(default_factory=list)
    jobs: int = DEFAULT_JOBS
    timeout_sec: int = 1800


@dataclass(frozen=True)
class CompatConfig:
    """兼容性检查配置。

    Attributes:
        rules (list[str]): 启用的规则名。
        report (Path): 兼容性报告路径。
    """

    rules: list[str] = field(default_factory=lambda: [
        "enum_class", "nested_class", "lambda", "rvalue_ref", "move",
        "variadic_template", "std_concurrency", "cxx11",
    ])
    report: Path = Path("reports/compat.txt")


@dataclass(frozen=True)
class TidyConfig:
    """clang-tidy 配置。

    Attributes:
        clang_tidy (list[str]): clang-tidy 候选列表，按顺序用 ``shutil.which``
            探测、第一个可用的生效。配置里可写字符串（等价于单元素列表）或
            字符串数组；字符串等价于单元素列表。
        compile_commands (Path | None): 显式 compile_commands 路径。
        extra_args (list[str]): 额外 clang-tidy 参数。
        report (Path): clang-tidy 报告路径。
        fail_on_warnings (bool): warning 诊断是否导致检查失败。
        db_stale_policy (str): 自动生成路径下既有编译数据库过期时的策略：
            ``warn``（默认，输出显著 WARNING 并重新生成）、
            ``regenerate``（不复用、总是重新生成）、
            ``ignore``（不检查新鲜度，直接复用）。显式
            ``compile_commands`` 只做校验与过期提示，不会被重写。
        groups (dict[str, bool]): 启用的检查组；组内检查项由 cxx_tools.audit
            维护，不读取项目的 .clang-tidy。
    """

    clang_tidy: list[str] = field(default_factory=lambda: ["clang-tidy"])
    compile_commands: Path | None = None
    extra_args: list[str] = field(default_factory=list)
    report: Path = Path("reports/clang-tidy.txt")
    fail_on_warnings: bool = True
    db_stale_policy: str = "warn"
    groups: dict[str, bool] = field(
        default_factory=lambda: {name: True for name in DEFAULT_TIDY_GROUPS})


@dataclass(frozen=True)
class AsanConfig:
    """ASan 构建配置。

    Attributes:
        build_dir (Path): ASan 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数。
        ldflags (list[str]): 链接参数。
    """

    build_dir: Path = Path("build/asan")
    output: Path | None = None
    compiler: str = "clang++"
    cxxflags: list[str] = field(
        default_factory=lambda: default_asan_cxxflags("clang++"))
    ldflags: list[str] = field(default_factory=lambda: ["-fsanitize=address"])


@dataclass(frozen=True)
class UbsanConfig:
    """UBSan 构建配置。

    Attributes:
        build_dir (Path): UBSan 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数；``checks`` 会另外追加 sanitizer 开关。
        ldflags (list[str]): 额外的链接参数；sanitizer 链接开关由 ``checks``
            推导，避免编译/链接两处配置漂移。
        checks (list[str]): UBSan sanitizer 组，默认 ``undefined``。
    """

    build_dir: Path = Path("build/ubsan")
    output: Path | None = None
    compiler: str = "clang++"
    cxxflags: list[str] = field(default_factory=lambda: [
        "-fno-sanitize-recover=all", "-fno-omit-frame-pointer", "-g",
    ])
    ldflags: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=lambda: ["undefined"])


@dataclass(frozen=True)
class DebugConfig:
    """Debug 构建配置。

    Attributes:
        build_dir (Path): Debug 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数。
    """

    build_dir: Path = Path("build/debug")
    output: Path | None = None
    compiler: str = "clang++"
    cxxflags: list[str] = field(default_factory=lambda: ["-g"])


@dataclass(frozen=True)
class CpdConfig:
    """PMD CPD 重复度检查配置。

    Attributes:
        dirs (list[str]): 参与重复度扫描的目录。
        excludes (list[str]): 排除路径。
        min_tokens (int): 判定重复的最小 token 数。
        ignore_identifiers (bool): 是否忽略标识符差异。
        ignore_literals (bool): 是否忽略字面量差异。
        language (str): CPD 语言标识。
        report (Path): 报告路径。
    """

    dirs: list[str] = field(default_factory=lambda: ["src"])
    excludes: list[str] = field(default_factory=list)
    min_tokens: int = 70
    ignore_identifiers: bool = False
    ignore_literals: bool = False
    language: str = "cpp"
    report: Path = Path("reports/cpd.txt")


@dataclass(frozen=True)
class TestProjectConfig:
    """独立测试工程配置（``[test_project]``）。

    测试是独立工程时，测试构建使用它自己的入口文件与构建系统，而不是主工程
    的入口；因此 source_dir、project_file、build_system 都可以与主工程不同。

    Attributes:
        source_dir (Path): 测试工程根目录（绝对路径）。
        build_system (str): ``cmake`` 或 ``qmake``；未配置时继承主工程。
        project_file (Path | None): 测试工程入口文件（绝对路径），配置值相对
            项目根解析，与 ``project.project_file``/cxx-ci/cxx-standardize 的
            语义一致；未配置时 cmake 取 ``<source_dir>/CMakeLists.txt``，qmake
            自动探测 ``<source_dir>`` 下唯一的 ``*.pro``。None 表示 qmake 工程
            没有唯一的 ``*.pro``，需要显式配置。
        build_dir (Path): 测试工程构建目录的基准（绝对路径）。ASan/UBSan 两个
            变体分别使用其下的 ``asan``、``ubsan`` 子目录，避免两套 sanitizer
            参数共用同一份构建缓存。
        configure_args (list[str]): configure 阶段追加给 cmake/qmake 的参数。
    """

    source_dir: Path = Path("tests")
    build_system: str = "cmake"
    project_file: Path | None = None
    build_dir: Path = Path("build/audit-tests")
    configure_args: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TestConfig:
    """测试运行配置（``[test]``）。

    没有 ``[test]`` 段（或 ``framework = "none"``）时 asan-test/ubsan-test 两项
    检查记 SKIPPED，不构建、不运行、不写运行期报告。

    Attributes:
        configured (bool): 配置里是否出现了 ``[test]`` 段。
        framework (str): ``qtest`` / ``gtest`` / ``ctest`` / ``custom`` /
            ``none``；未配置时为空串。
        executables (list[str]): qtest/gtest 的测试程序路径或 glob 模式。
            相对模式先按本变体测试构建目录解析，再按项目根解析；绝对路径
            原样使用。可执行文件由测试构建产出，因此预检不校验它们是否存在。
        args (list[str]): 追加给每个测试程序（或 ctest）的参数。
        commands (list): custom 框架的命令列表；每项是 argv 数组，或按平台
            规则拆分的命令字符串。
        cwd (Path | None): 测试命令的工作目录；None 表示按框架取默认值
            （ctest 用构建目录，其余用项目根）。
        env (dict[str, str]): 追加/覆盖的测试环境变量，例如自定义
            ``ASAN_OPTIONS``。
        report_asan (Path): ASan 测试运行报告路径；可在 ``[test]`` 里显式配置，
            相对项目根解析，缺省为 ``[reports].dir/test-asan.txt``。
        report_ubsan (Path): UBSan 测试运行报告路径；可在 ``[test]`` 里显式配置，
            相对项目根解析，缺省为 ``[reports].dir/test-ubsan.txt``。
    """

    configured: bool = False
    framework: str = ""
    executables: list[str] = field(default_factory=list)
    args: list[str] = field(default_factory=list)
    commands: list = field(default_factory=list)
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    report_asan: Path = Path("reports/test-asan.txt")
    report_ubsan: Path = Path("reports/test-ubsan.txt")


@dataclass(frozen=True)
class ToolsConfig:
    """外部工具覆盖配置。

    Attributes:
        make (str): make 可执行文件名。缺省 ``"make"``；Windows 上缺省值会
            换成平台实际实现（mingw32-make / make / jom / nmake），显式写
            其它值时原样使用。
        ctest (str): ctest 可执行文件名或路径；仅在 ``test.framework = "ctest"``
            时使用。
    """

    make: str = "make"
    ctest: str = "ctest"


@dataclass(frozen=True)
class ReportConfig:
    """报告目录配置。

    Attributes:
        dir (Path): 各检查默认报告目录，也是 summary 文件目录。
    """

    dir: Path = Path("reports")


@dataclass(frozen=True)
class Config:
    """cxx-audit 的完整配置对象。

    Attributes:
        config_path (Path): 配置文件路径。
        project (ProjectConfig): 项目配置。
        compat (CompatConfig): 兼容性检查配置。
        tidy (TidyConfig): clang-tidy 配置。
        asan (AsanConfig): ASan 配置。
        ubsan (UbsanConfig): UBSan 配置。
        debug (DebugConfig): Debug 构建配置。
        cpd (CpdConfig): CPD 配置。
        tools (ToolsConfig): 外部工具覆盖配置。
        reports (ReportConfig): 报告目录配置。
        test (TestConfig): 测试运行配置。
        test_project (TestProjectConfig | None): 独立测试工程配置；None 表示
            测试集成在主工程里。
    """

    config_path: Path
    project: ProjectConfig
    compat: CompatConfig
    tidy: TidyConfig
    asan: AsanConfig
    ubsan: UbsanConfig
    debug: DebugConfig
    cpd: CpdConfig
    tools: ToolsConfig
    reports: ReportConfig
    test: TestConfig = field(default_factory=TestConfig)
    test_project: TestProjectConfig | None = None


# 构建变体名 → 配置段属性。注册表校验、工具链预检、构建检查与构建器都按
# 变体名取同一段配置；这个映射只在这里维护一份。
_BUILD_SECTIONS = {"asan": "asan", "ubsan": "ubsan", "debug": "debug"}


def build_section(cfg: Config, kind: str):
    """返回构建变体（``asan``/``ubsan``/``debug``）对应的配置段。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): 构建变体名。

    Returns:
        AsanConfig | UbsanConfig | DebugConfig: 该变体的配置段。

    Raises:
        KeyError: 变体名未知。
    """
    return getattr(cfg, _BUILD_SECTIONS[kind])
