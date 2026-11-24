# -*- coding: utf-8 -*-
"""配置的领域模型：每个配置段一个 dataclass。

这里只有数据形状与默认值，不做解析——解析在 parse.py，校验在 validate.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ...common.cli import DEFAULT_JOBS
from ..rules import DEFAULT_TIDY_GROUPS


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


@dataclass(frozen=True)
class CompatConfig:
    """兼容性检查配置。

    Attributes:
        enabled (bool): 是否启用兼容性检查。
        rules (list[str]): 启用的规则名。
        report (Path): 兼容性报告路径。
    """

    enabled: bool = True
    rules: list[str] = field(default_factory=lambda: [
        "enum_class", "nested_class", "lambda", "rvalue_ref", "move",
        "variadic_template", "std_concurrency", "cxx11",
    ])
    report: Path = Path("reports/compat.txt")


@dataclass(frozen=True)
class TidyConfig:
    """clang-tidy 配置。

    Attributes:
        enabled (bool): 是否启用。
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

    enabled: bool = True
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
        enabled (bool): 是否构建 ASan 版本。
        build_dir (Path): ASan 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数。
        ldflags (list[str]): 链接参数。
    """

    enabled: bool = True
    build_dir: Path = Path("build/asan")
    output: Path | None = None
    compiler: str = "clang++"
    cxxflags: list[str] = field(default_factory=lambda: [
        "-fsanitize=address", "-fsanitize-address-use-after-return=always",
        "-fno-omit-frame-pointer", "-g",
    ])
    ldflags: list[str] = field(default_factory=lambda: ["-fsanitize=address"])


@dataclass(frozen=True)
class UbsanConfig:
    """UBSan 构建配置。

    Attributes:
        enabled (bool): 是否构建 UBSan 版本。
        build_dir (Path): UBSan 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数；``checks`` 会另外追加 sanitizer 开关。
        ldflags (list[str]): 额外的链接参数；sanitizer 链接开关由 ``checks``
            推导，避免编译/链接两处配置漂移。
        checks (list[str]): UBSan sanitizer 组，默认 ``undefined``。
    """

    enabled: bool = True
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
        enabled (bool): 是否构建 Debug 版本。
        build_dir (Path): Debug 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数。
    """

    enabled: bool = True
    build_dir: Path = Path("build/debug")
    output: Path | None = None
    compiler: str = "clang++"
    cxxflags: list[str] = field(default_factory=lambda: ["-g"])


@dataclass(frozen=True)
class CpdConfig:
    """PMD CPD 重复度检查配置。

    Attributes:
        enabled (bool): 是否启用。
        dirs (list[str]): 参与重复度扫描的目录。
        excludes (list[str]): 排除路径。
        min_tokens (int): 判定重复的最小 token 数。
        ignore_identifiers (bool): 是否忽略标识符差异。
        ignore_literals (bool): 是否忽略字面量差异。
        language (str): CPD 语言标识。
        report (Path): 报告路径。
    """

    enabled: bool = True
    dirs: list[str] = field(default_factory=lambda: ["src"])
    excludes: list[str] = field(default_factory=list)
    min_tokens: int = 70
    ignore_identifiers: bool = False
    ignore_literals: bool = False
    language: str = "cpp"
    report: Path = Path("reports/cpd.txt")


@dataclass(frozen=True)
class ToolsConfig:
    """外部工具覆盖配置。

    Attributes:
        make (str): make 可执行文件名。缺省 ``"make"``；Windows 上缺省值会
            换成平台实际实现（mingw32-make / make / jom / nmake），显式写
            其它值时原样使用。
    """

    make: str = "make"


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
        path (Path): 配置文件路径。
        project (ProjectConfig): 项目配置。
        compat (CompatConfig): 兼容性检查配置。
        tidy (TidyConfig): clang-tidy 配置。
        asan (AsanConfig): ASan 配置。
        ubsan (UbsanConfig): UBSan 配置。
        debug (DebugConfig): Debug 构建配置。
        cpd (CpdConfig): CPD 配置。
        tools (ToolsConfig): 外部工具覆盖配置。
        reports (ReportConfig): 报告目录配置。
    """

    path: Path
    project: ProjectConfig
    compat: CompatConfig
    tidy: TidyConfig
    asan: AsanConfig
    ubsan: UbsanConfig
    debug: DebugConfig
    cpd: CpdConfig
    tools: ToolsConfig
    reports: ReportConfig
