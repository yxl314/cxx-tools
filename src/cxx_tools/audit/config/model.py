# -*- coding: utf-8 -*-
"""配置的领域模型：每个配置段一个 dataclass。

这里只有数据形状与默认值，不做解析——解析在 parse.py，校验在 validate.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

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
            数据库生成，不影响 ASan/UBSan/Valgrind 的构建配置。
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
            字符串数组；字符串形式保持与旧配置兼容。
        compile_commands (Path | None): 显式 compile_commands 路径。
        extra_args (list[str]): 额外 clang-tidy 参数。
        jobs (int): 并行任务数；必须大于 0。
        report (Path): clang-tidy 报告路径。
        fail_on_warnings (bool): warning 诊断是否导致检查失败。
        db_stale_policy (str): 既有编译数据库过期时的策略：
            ``warn``（默认，输出显著 WARNING 后仍使用）、
            ``regenerate``（自动生成路径下不复用、总是重新生成）、
            ``ignore``（不检查新鲜度）。
        groups (dict[str, bool]): 启用的检查组；组内检查项由 cxx_tools.audit
            维护，不读取项目的 .clang-tidy。
    """

    enabled: bool = True
    clang_tidy: list[str] = field(default_factory=lambda: ["clang-tidy"])
    compile_commands: Path | None = None
    extra_args: list[str] = field(default_factory=list)
    jobs: int = 4
    report: Path = Path("reports/clang-tidy.txt")
    fail_on_warnings: bool = True
    db_stale_policy: str = "warn"
    groups: dict[str, bool] = field(
        default_factory=lambda: {name: True for name in DEFAULT_TIDY_GROUPS})


@dataclass(frozen=True)
class LifecycleConfig:
    """程序运行生命周期的公共字段。

    ASan、UBSan 与 Valgrind 都要"构建 → 起进程 → 跑钩子 → 收报告"，这段
    配置完全相同。抽成基类后，生命周期字段只维护一份。

    ``timeout_sec`` 与 ``warmup_sec`` 为 None 表示继承 ``[run]`` 的同名字段。

    Attributes:
        timeout_sec (int | None): 等待退出的超时；None 表示继承 ``[run]``。
        warmup_sec (int | None): 启动后等待时间；None 表示继承 ``[run]``。
        stop (list[str]): 触发正常退出的 hook。
        pre (list[str]): 启动前 hook。
        post (list[str]): 退出后 hook。
        command (list[str]): 覆盖 ``[run].command`` 的运行命令。
        env (dict[str, str]): 追加到进程环境的变量。
    """

    timeout_sec: int | None = None
    warmup_sec: int | None = None
    stop: list[str] = field(default_factory=list)
    pre: list[str] = field(default_factory=list)
    post: list[str] = field(default_factory=list)
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AsanConfig(LifecycleConfig):
    """ASan 构建、运行和报告配置。

    Attributes:
        enabled (bool): 是否启用。
        build_dir (Path): ASan 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        targets (list[str]): 覆盖 ``project.target`` 的 target 列表。
        target_args (dict[str, list[str]]): 按 target 追加的运行参数。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数。
        ldflags (list[str]): 链接参数。
        checks (list[str]): 内置 ASan 检查项。
        options (dict[str, str]): 透传给 ASAN_OPTIONS 的选项。
        report (Path): 汇总报告路径。
    """

    enabled: bool = True
    build_dir: Path = Path("build/asan")
    output: Path | None = None
    targets: list[str] = field(default_factory=list)
    target_args: dict[str, list[str]] = field(default_factory=dict)
    compiler: str = "clang++"
    cxxflags: list[str] = field(default_factory=lambda: [
        "-fsanitize=address", "-fsanitize-address-use-after-return=always",
        "-fno-omit-frame-pointer", "-g",
    ])
    ldflags: list[str] = field(default_factory=lambda: ["-fsanitize=address"])
    checks: list[str] = field(default_factory=lambda: [
        "detect_leaks", "detect_stack_use_after_return"
    ])
    options: dict[str, str] = field(default_factory=dict)
    report: Path = Path("reports/asan.txt")


@dataclass(frozen=True)
class UbsanConfig(LifecycleConfig):
    """UBSan 构建、运行和报告配置。

    Attributes:
        enabled (bool): 是否启用；默认开启，与 ASan 同等地位。
        build_dir (Path): UBSan 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        targets (list[str]): 覆盖 ``project.target`` 的 target 列表。
        target_args (dict[str, list[str]]): 按 target 追加的运行参数。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数；``checks`` 会另外追加 sanitizer 开关。
        ldflags (list[str]): 额外的链接参数；sanitizer 链接开关由 ``checks``
            推导，避免编译/链接两处配置漂移。
        checks (list[str]): UBSan sanitizer 组，默认 ``undefined``。
        options (dict[str, str]): 透传给 ``UBSAN_OPTIONS`` 的选项。
        report (Path): 汇总报告路径。
    """

    enabled: bool = True
    build_dir: Path = Path("build/ubsan")
    output: Path | None = None
    targets: list[str] = field(default_factory=list)
    target_args: dict[str, list[str]] = field(default_factory=dict)
    compiler: str = "clang++"
    cxxflags: list[str] = field(default_factory=lambda: [
        "-fno-sanitize-recover=all", "-fno-omit-frame-pointer", "-g",
    ])
    ldflags: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=lambda: ["undefined"])
    options: dict[str, str] = field(default_factory=dict)
    report: Path = Path("reports/ubsan.txt")


@dataclass(frozen=True)
class ValgrindConfig(LifecycleConfig):
    """Valgrind 构建、运行和报告配置。

    Attributes:
        enabled (bool): 是否启用。
        build_dir (Path): Debug 构建目录。
        output (Path | None): 复制后的可执行文件路径。
        targets (list[str]): 覆盖 ``project.target`` 的 target 列表。
        target_args (dict[str, list[str]]): 按 target 追加的运行参数。
        compiler (str): C++ 编译器。
        cxxflags (list[str]): 编译参数。
        tool (str): ``memcheck``、``helgrind`` 或 ``drd``。
        checks (list[str]): Memcheck 检查项。
        extra_args (list[str]): 透传给 Valgrind 的参数。
        report (Path): 汇总报告路径。
    """

    enabled: bool = True
    build_dir: Path = Path("build/debug")
    output: Path | None = None
    targets: list[str] = field(default_factory=list)
    target_args: dict[str, list[str]] = field(default_factory=dict)
    compiler: str = "clang++"
    cxxflags: list[str] = field(default_factory=lambda: ["-g"])
    tool: str = "memcheck"
    checks: list[str] = field(default_factory=lambda: ["leaks", "uninitialized"])
    extra_args: list[str] = field(default_factory=list)
    report: Path = Path("reports/valgrind.txt")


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
class RunConfig:
    """程序运行生命周期配置。

    ``pre``、``stop``、``post`` 均为 shell 命令列表。

    Attributes:
        command (list[str]): 运行命令；空表示运行构建产物。
        args (list[str]): 追加到运行命令后的参数。
        env (dict[str, str]): 追加到进程环境的变量。
        timeout_sec (int): 等待退出的超时。
        warmup_sec (int): 启动后等待时间。
        pre (list[str]): 启动前 hook。
        post (list[str]): 退出后 hook。
        stop (list[str]): 触发正常退出的 hook。
        stop_timeout_sec (int): terminate 后等待退出、以及 stop hook 的超时。
    """

    command: list[str] = field(default_factory=list)
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    timeout_sec: int = 60
    warmup_sec: int = 0
    pre: list[str] = field(default_factory=list)
    post: list[str] = field(default_factory=list)
    stop: list[str] = field(default_factory=list)
    stop_timeout_sec: int = 20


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
        valgrind (ValgrindConfig): Valgrind 配置。
        cpd (CpdConfig): CPD 配置。
        run (RunConfig): 运行生命周期配置。
        tools (ToolsConfig): 外部工具覆盖配置。
        reports (ReportConfig): 报告目录配置。
    """

    path: Path
    project: ProjectConfig
    compat: CompatConfig
    tidy: TidyConfig
    asan: AsanConfig
    ubsan: UbsanConfig
    valgrind: ValgrindConfig
    cpd: CpdConfig
    run: RunConfig
    tools: ToolsConfig
    reports: ReportConfig
