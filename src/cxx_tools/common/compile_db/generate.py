# -*- coding: utf-8 -*-
"""编译数据库生成编排：生成器序列、命令构造与原生 ``make -n`` 回退。

audit 与 standardize 的生成步骤相似（按各自顺序尝试 cmake/qmake/bear/compiledb，
失败回退到内置 ``make -n -B`` 解析器），真正不同的只有策略：生成器集合与顺序、
命令参数、错误模型与提示文案。本模块提供参数化的公共部分：命令构造
（:func:`cmake_configure_command` 等）、生成器序列执行
（:func:`run_database_generators`）与原生 ``make -n`` 生成
（:func:`generate_native_database`）。本模块不打印提示、不抛工具异常，提示与
错误模型由工具通过 ``on_failure``/``StepOutcome`` 决定。
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import host
from ..process import CommandResult
from .constants import CMAKE_EXPORT_ARGUMENT
from .database import database_path, load_entries, write_database
from .make import parse_make_compile_commands, parse_make_dry_run


# ---- 命令构造 ----


def cmake_configure_command(cmake: str, root, build_dir, *, extra=(),
                            export_commands: bool = False,
                            build_type: str = "", compiler: str = "",
                            flags=(), ldflags=()) -> list[str]:
    """构造 ``cmake -S ... -B ...`` configure 命令（构建与生成数据库共用）。

    参数顺序：构建类型、C++ 编译器、导出开关、C++ 编译参数、链接参数，最后是
    调用方的额外参数（``extra``）。
    """
    command = [cmake, "-S", str(root), "-B", str(build_dir)]
    if build_type:
        command.append("-DCMAKE_BUILD_TYPE=" + build_type)
    if compiler:
        command.append("-DCMAKE_CXX_COMPILER=" + compiler)
    if export_commands:
        command.append(CMAKE_EXPORT_ARGUMENT)
    if flags:
        command.append("-DCMAKE_CXX_FLAGS=" + " ".join(flags))
    if ldflags:
        command.append("-DCMAKE_EXE_LINKER_FLAGS=" + " ".join(ldflags))
    command.extend(extra)
    return command


def qmake_configure_command(qmake: str, project_file, *, arguments=(),
                            project_first: bool = True) -> list[str]:
    """构造 qmake configure 命令。

    工程文件位置是对外调用契约：audit 的工程文件在变量赋值之前；standardize
    的 ``qmake_args``（如 ``-after CONFIG-=precompile_header``）必须放在工程
    文件之前，qmake 按出现顺序解析。``project_first`` 选择两种顺序。
    """
    if project_first:
        return [qmake, str(project_file)] + list(arguments)
    return [qmake] + list(arguments) + [str(project_file)]


def bear_command(bear: str, make: str, *, make_arguments=()) -> list[str]:
    """构造 ``bear -- <make> ...`` 命令；``make_arguments`` 原样交给 make。"""
    return [bear, "--", make] + list(make_arguments)


def compiledb_dry_run_command(compiledb: str, make: str) -> list[str]:
    """构造 compiledb 当前 CLI 的 ``--no-build`` make 命令。

    ``compiledb -n -f make -c <make>`` 使用 compiledb 的 ``make`` 子命令并
    显式指定 make 可执行文件；``-n`` 表示只生成数据库、不实际构建，
    ``-f`` 覆盖旧数据库，避免重新生成时合并已失效的条目。
    """
    return [compiledb, "-n", "-f", "make", "-c", make]


# ---- 生成器序列 ----


@dataclass(frozen=True)
class StepOutcome:
    """回调式生成步骤的结果。

    ``error`` 是失败类别（``command``/``missing``/``empty``/``write`` 等），
    ``detail`` 是失败详情，``entries`` 是成功时的条目数。
    """

    ok: bool
    error: str = ""
    detail: str = ""
    result: CommandResult | None = None
    entries: int = 0


@dataclass(frozen=True)
class DatabaseGenerator:
    """一次生成尝试：命令式（``command``）由执行器运行，回调式（``attempt``）
    自己执行并返回 :class:`StepOutcome`；``on_attempt`` 在尝试前调用，供工具
    打印/记录"即将回退到 X"的提示。"""

    name: str
    command: tuple[str, ...] | None = None
    attempt: Callable[[], StepOutcome] | None = None
    cwd: Path | None = None
    env: dict[str, str] | None = None
    timeout: int | None = None
    on_attempt: Callable[[], None] | None = None

    def __post_init__(self):
        """拒绝既没有命令也没有回调的生成器。"""
        if (self.command is None) == (self.attempt is None):
            raise ValueError(
                "生成器 {0} 必须有且只有一个 command 或 attempt".format(
                    self.name))


@dataclass(frozen=True)
class GeneratorFailure:
    """一次失败的生成尝试：生成器名、失败类别、详情与命令结果。"""

    generator: str
    error: str
    detail: str = ""
    result: CommandResult | None = None


@dataclass
class GenerationOutcome:
    """生成器序列结果：成功时带 ``database``，失败时 ``failures`` 含全部记录。"""

    generator: str = ""
    database: Path | None = None
    entries: int = 0
    failures: list = field(default_factory=list)


def _run_generator_command(generator: DatabaseGenerator, build_dir: Path,
                           run) -> CommandResult:
    """执行命令式生成器；``run`` 需接受用到的 cwd/env/timeout 关键字参数。"""
    kwargs = {"cwd": generator.cwd if generator.cwd is not None else build_dir}
    if generator.env is not None:
        kwargs["env"] = generator.env
    if generator.timeout is not None:
        kwargs["timeout"] = generator.timeout
    return run(list(generator.command), **kwargs)


def _database_is_empty(path: Path) -> bool:
    """判断刚生成的数据库文件是否是空数组 ``[]``。

    ``database.inspect_database`` 对**显式指定的用户数据库**保持「空库不算
    损坏」的口径（用户可能只想让工具跑一次空审计）；但生成器刚写出的空库
    不能算生成成功：compiledb 在 qmake 影子构建里会 rc=0 写 ``[]``，若当成
    成功，audit 不再回退 native/bear，报「没有可审计的 TU」，standardize
    则静默跳过 tidy。无法读取/不是 JSON 数组时返回 False，交给 validate 或
    后续损坏恢复链路处理。

    Args:
        path (Path): 刚生成的 compile_commands.json 路径。

    Returns:
        bool: 可解析且是空数组时返回 True。
    """
    entries = load_entries(path)
    return entries is not None and not entries


def run_database_generators(generators, build_dir, run, *,
                            validate=None, discard_existing: bool = False,
                            on_failure=None) -> GenerationOutcome:
    """按顺序尝试生成器，返回第一个成功且通过校验的数据库。

    每个生成器成功后都要过 ``validate``（若提供）。所有失败都记进返回值的
    ``failures`` 并立即回调 ``on_failure``，让工具按真实顺序打印/记录提示；
    是否把失败升级成异常由 ``on_failure`` 决定（例如 cmake/qmake 配置失败）。

    Args:
        generators: 按尝试顺序排列的 :class:`DatabaseGenerator`。
        build_dir: 构建目录（数据库默认位置与默认工作目录）。
        run (callable): 命令执行函数，例如 ``run(command, cwd=...)``。
        validate (callable | None): 校验函数 ``path -> list[str]``；None 不校验。
        discard_existing (bool): 尝试前是否删除既有数据库。
        on_failure (callable | None): 每次失败后的回调，接收
            :class:`GeneratorFailure`。

    Returns:
        GenerationOutcome: 成功时带 ``database``；全部失败时 ``failures`` 含
        全部失败记录。
    """
    directory = Path(build_dir)
    path = database_path(directory)
    if discard_existing and path.exists():
        path.unlink()
    failures = []
    for generator in generators:
        if generator.on_attempt is not None:
            generator.on_attempt()
        if generator.command is not None:
            result = _run_generator_command(generator, directory, run)
            outcome = StepOutcome(ok=result.ok, error="command",
                                  detail=result.output, result=result)
        else:
            outcome = generator.attempt()
        if not outcome.ok:
            failure = GeneratorFailure(generator.name, outcome.error,
                                       outcome.detail, outcome.result)
        elif not path.is_file():
            failure = GeneratorFailure(generator.name, "missing", str(path),
                                       outcome.result)
        else:
            problems = validate(path) if validate is not None else []
            if problems:
                failure = GeneratorFailure(generator.name, "invalid",
                                           "；".join(problems), outcome.result)
            elif _database_is_empty(path):
                failure = GeneratorFailure(
                    generator.name, "empty",
                    "生成的编译数据库为空（0 条命令）：{0}".format(path),
                    outcome.result)
            else:
                return GenerationOutcome(generator=generator.name,
                                         database=path, entries=outcome.entries,
                                         failures=failures)
        failures.append(failure)
        if on_failure is not None:
            on_failure(failure)
    return GenerationOutcome(failures=failures)


# ---- 原生 make -n -B 生成 ----

# make 的目录提示是 gettext 翻译文案（中文 ``进入目录“...”``），解析器以英文
# ``Entering/Leaving directory`` 为契约，因此这里强制 C locale；run_command
# 会把它们与当前环境合并。非英文形态在解析层只有不依赖文案的兜底，不作为
# 契约（否则系统 locale 一变就会悄悄丢条目）。
_MAKE_LOCALE_ENV = {"LC_ALL": "C", "LANG": "C"}


def make_tool_name(name: str) -> str:
    """返回本平台实际使用的 make 工具名。

    配置缺省值是 ``make``（为了模板和文档保持简单），Windows 上没有这个
    名字、只有 ``mingw32-make``/``make``/``jom``/``nmake``；缺省值在 Windows
    上换成平台实际的 make 实现。显式配置的其它值原样使用。

    Args:
        name (str): 配置里的 make 名字。

    Returns:
        str: make 可执行文件名。
    """
    if name == "make" and host.is_windows():
        return host.default_make()
    return name


@dataclass
class NativeDatabase:
    """``make -n -B`` 原生生成编译数据库的结果。

    Attributes:
        ok (bool): 解析出条目且写盘成功（make 返回码非 0 但解析出条目时仍为
            True，见 ``warning``）。
        entries (list[dict]): 解析出的条目。
        database (Path | None): 写出的数据库路径。
        result (CommandResult | None): make 的运行结果，供调用方打印输出。
        error (str): 失败类别：``command``/``empty``/``write``；成功为空串。
        detail (str): 失败详情（命令失败时的 stderr 摘要、写盘失败文本）。
        warning (str): 成功时的非致命提示（例如 make 返回码非 0 但 stdout
            里仍解析出完整编译命令）。
    """

    ok: bool
    entries: list = field(default_factory=list)
    database: Path | None = None
    result: CommandResult | None = None
    error: str = ""
    detail: str = ""
    warning: str = ""


# qmake 的顶层 Makefile 在 SUBDIRS 工程里声明 ``qmake_all`` 目标：只配置
# 子工程（建子目录、写子 Makefile），不编译。干跑前执行它，才不会因为
# ``@test -d lib/ || mkdir -p lib/`` 在 ``-n`` 下不执行、而含 ``$(MAKE)`` 的
# 递归行被真实执行导致 ``cd lib/`` 失败。
_QMAKE_ALL_TARGET_RE = re.compile(r"(?m)^qmake_all[ \t]*:")

# 失败详情（写进 GeneratorFailure.detail）只保留有限长度的输出：make 的
# stderr 可能成百上千行，提示文案要可读。
_FAILURE_DETAIL_LIMIT = 4000


def _prepare_qmake_build_directories(make: str, build_dir, run) -> None:
    """qmake SUBDIRS 影子构建：干跑前先执行 ``make qmake_all``。

    GNU make 在 ``-n`` 下不执行 recipe 里的 ``mkdir``（qmake 把
    ``@test -d lib/ || mkdir -p lib/`` 与含 ``$(MAKE)`` 的递归行放在两条
    recipe 里），但会真实执行含 ``$(MAKE)`` 的行，于是全新构建目录里
    ``cd lib/`` 直接失败、干跑 rc=2 且没有子工程编译命令。先跑
    ``qmake_all`` 只做配置（生成子目录与子 Makefile），不产生构建产物，
    之后干跑才能进入子工程。CMake 的 Makefile 没有该目标，直接跳过。

    Args:
        make (str): make 可执行文件路径或命令名。
        build_dir (str | Path): make 的工作目录。
        run (callable): ``run(command, cwd=..., env=...) -> CommandResult``。

    Returns:
        None: 失败（没有目标、qmake 不可用等）时静默返回，让干跑照常尝试。
    """
    makefile = Path(build_dir) / "Makefile"
    try:
        text = makefile.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    if _QMAKE_ALL_TARGET_RE.search(text) is None:
        return
    try:
        run([make, "qmake_all"], cwd=build_dir,
            env=dict(_MAKE_LOCALE_ENV))
    except OSError:
        return


def _make_failure_detail(result: CommandResult) -> str:
    """把 make 失败输出整理成可读的失败详情。

    audit 侧把 ``NativeDatabase.detail`` 当 make 日志打印；不填时用户只看到
    「（无输出）」，而真实原因在 ``result.stderr``（例如
    ``No rule to make target ...``）。这里优先 stderr，其次 stdout，并截断
    到可读长度。

    Args:
        result (CommandResult): make 的执行结果。

    Returns:
        str: 失败详情文本。
    """
    text = (result.stderr or "").strip()
    if not text:
        text = (result.stdout or "").strip()
    if not text:
        return "make 返回码 {0}（无输出）".format(result.returncode)
    if len(text) > _FAILURE_DETAIL_LIMIT:
        text = text[:_FAILURE_DETAIL_LIMIT] + "\n…（输出已截断）"
    return text


def generate_native_database(make: str, build_dir, run, root=None,
                             mode: str = "strict") -> NativeDatabase:
    """执行 ``make -n -B``，按 UTF-8 解析输出并写出 compile_commands.json。

    不经过 compiledb：它按非 UTF-8 解码 make 输出，工作区路径含中文时会生成
    mojibake 数据库。调用方注入 ``run``（一般是
    :func:`cxx_tools.common.process.run_command`），本函数只负责执行、解析与
    写盘，不打印任何提示。

    make 以 ``LC_ALL=C``/``LANG=C`` 运行：递归 make 的目录提示是 gettext 翻译
    文案，解析器只把英文 ``Entering/Leaving directory`` 当契约，固定 locale
    才能保证中文等环境下目录栈仍被正确跟踪（否则严格口径在递归构建里会丢掉
    全部条目的 directory）。

    qmake SUBDIRS 工程在全新建构目录里干跑必然失败（目录创建 recipe 在
    ``-n`` 下不执行，递归 make 行却被真实执行），因此先探测 ``qmake_all``
    目标并只做配置；干跑本身带 ``-k``（keep-going），让某个子工程因缺少
    跨子工程产物失败时其余子工程仍打印编译命令。make 返回码不再是成功与否
    的唯一判据：只要 stdout/stderr 里解析出条目就写盘成功，返回码非 0 记在
    :attr:`NativeDatabase.warning` 里（CMake/qmake 的 Makefile 在未构建目录
    上常见 rc=2 但编译命令完整）。

    Args:
        make (str): make 可执行文件路径或命令名。
        build_dir (str | Path): make 的工作目录，也是数据库输出目录。
        run (callable): ``run(command, cwd=..., env=...) -> CommandResult``。
        root (Path | None): 项目根目录；严格口径解析相对源文件时使用。
        mode (str): ``strict`` 用 :func:`parse_make_dry_run`（要求源文件已
            存在、输出绝对路径）；``loose`` 用
            :func:`parse_make_compile_commands`（保留命令行原始写法）。

    Returns:
        NativeDatabase: 生成结果；失败时 ``error`` 说明原因。
    """
    _prepare_qmake_build_directories(make, build_dir, run)
    result = run([make, "-n", "-B", "-k"], cwd=build_dir,
                 env=dict(_MAKE_LOCALE_ENV))
    # 返回码只作提示：-k 下父目标失败（例如 CMake/qmake 的跨子工程产物
    # 依赖在未构建目录上不成立）时，前面/其它子目标的编译命令仍完整可用。
    if mode == "loose":
        entries = parse_make_compile_commands(result.stdout, build_dir)
    else:
        entries = parse_make_dry_run(result.output, build_dir, root)
    if not entries:
        if result.returncode != 0:
            return NativeDatabase(False, result=result, error="command",
                                  detail=_make_failure_detail(result))
        return NativeDatabase(False, result=result, error="empty")
    path = database_path(build_dir)
    try:
        write_database(path, entries)
    except OSError as exc:
        return NativeDatabase(False, entries=entries, result=result,
                              error="write", detail=str(exc))
    warning = ""
    if result.returncode != 0:
        warning = ("make -n -B 返回码为 {0}（部分目标失败），已按解析出的 "
                   "{1} 条编译命令生成数据库".format(
                       result.returncode, len(entries)))
    return NativeDatabase(True, entries=entries, database=path, result=result,
                          warning=warning)
