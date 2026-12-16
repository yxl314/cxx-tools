# -*- coding: utf-8 -*-
"""clang-tidy 检查。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import posixpath
import re
import signal
import subprocess
import tempfile
import threading
import time

from ...common import host
from ...common.compile_db.constants import (DB_FILENAME,
                                             TRANSLATION_UNIT_SUFFIXES)
from ...common.compile_db.database import (database_source_files, load_entries,
                                           write_database)
from ...common.compile_db.entries import entry_arguments, entry_directory
from ...common.compile_db.tidy import (clean_database_entries,
                                       framework_header_advice,
                                       is_mingw_compiler,
                                       tidy_target_arguments)
from ...common.exit_codes import EXIT_TIMEOUT
from ...common.tools import require_tool_candidates
from ..build import Builder, _skipped_dirs
from ..config.model import Config
from ..config.validate import check_write_file
from ..errors import BuildError
from ...common.errors import ConfigError
from ...common.paths import display_path, ensure_dir
from ...common.process import CommandResult, run_command
from ..report import error_result
from ..sources import iter_sources
from ..types import CheckResult
from ..rules import TIDY_GROUPS

# clang-tidy 诊断头行固定为 ``file:line:col: warning:/error:``（path 从列 0
# 开始）；告警打印的源码上下文行（``  12 | ...``）与 ``note:`` 行不是新的
# 诊断。按行子串统计会把代码里的 "error:" 字样（注释/字符串）当成错误。
_TIDY_DIAGNOSTIC = re.compile(
    r"^[^\s].*?:\d+:\d+: (?:fatal )?(error|warning):")

# clang-tidy 21/22 的 Checks glob 里 ``clang-diagnostic-*`` 不匹配任何已注册
# 检查项：只开 compiler_warnings 时，``-*`` 展开后检查集为空，clang-tidy 会
# 拒绝运行（打印整段 usage + "Error: no checks enabled."）。但编译器诊断在
# "至少有一个已注册检查"时仍会按 clang-diagnostic-* 正常输出，因此单独启用该
# 组时补一个默认不产生诊断的内置检查占位（readability-identifier-naming 在
# 没有 CheckOptions 时不会报任何问题）。
_COMPILER_WARNINGS_SENTINEL = "readability-identifier-naming"

# 路径分隔符字符类：正则同时接受 "/" 与 "\\"（Windows 诊断路径两种都可能
# 出现，POSIX 只有 "/"）。clang-tidy 用 POSIX ERE 匹配，字符类里的"\\"按
# 字面或转义处理都覆盖反斜杠，因此两种解释下行为一致。
_PATH_SEP = r"[/\\]"


def tidy_checks(groups: dict[str, bool]) -> list[str]:
    """按启用的组展开 clang-tidy 检查项（报告与 dry-run 共用）。

    Args:
        groups (dict[str, bool]): 组开关。

    Returns:
        list[str]: 去重后的检查项；始终以 ``-*`` 开头清空默认集合。
    """
    checks = ["-*"]
    for name, members in TIDY_GROUPS.items():
        if not groups.get(name):
            continue
        for check in members:
            if check not in checks:
                checks.append(check)
    if set(checks[1:]) == {"clang-diagnostic-*"}:
        # 只有 compiler_warnings 组时给 clang-tidy 一个可注册的最小检查集，
        # 否则它认为"没有启用任何检查"直接拒绝运行。
        checks.append(_COMPILER_WARNINGS_SENTINEL)
    return checks


def _path_regex(path_text: str) -> str:
    """把路径转成"分隔符不敏感"的正则片段。

    Windows 上 ``str(Path)`` 用反斜杠，而 clang 在 Windows 上的诊断路径
    可能同时出现 ``\\`` 与 ``/``；用字符类 ``[/\\]`` 两种都匹配，POSIX
    路径（只有 ``/``）行为不变。

    Args:
        path_text (str): 路径文本（``/`` 或 ``\\`` 分隔均可）。

    Returns:
        str: 各路径段转义后用分隔符字符类连接的正则；空路径返回空串。
    """
    normalized = path_text.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    return _PATH_SEP.join(re.escape(part) for part in parts)


def _project_include_dirs(compile_db: Path, root: Path,
                          skipped: tuple[Path, ...] = ()) -> list[str]:
    """从编译数据库提取项目自己的头文件目录（相对项目根）。

    HeaderFilterRegex 只覆盖 ``project.sources`` 时，标准 CMake 布局
    （``sources = ["src"]``、公开头文件在 ``include/``）下头文件诊断会被
    clang-tidy 按 HeaderFilterRegex 静默丢弃。这里把编译数据库里落在项目根内
    的 ``-I`` 目录也纳入过滤范围：

    * 只收 ``-I``：``-isystem``/``-idirafter`` 等表示系统/第三方头目录，
      纳入会把第三方头文件告警带进审计；
    * 注意普通 ``-I`` 无法区分"项目自有头目录"与"项目根内 vendored 第三方
      目录"（例如 ``third_party/`` 用 ``target_include_directories`` 引入）：
      这类根内 vendored 头会被纳入过滤并可能产生告警，用户文档建议 vendored
      头改用 ``-isystem`` 引入；
    * 目录必须真实存在、位于项目根内且不是项目根本身（放开整根等于不过滤）；
    * 构建目录（``project.build_dir``、各变体构建目录、测试工程构建目录）下的
      生成头目录跳过，避免对生成代码出告警。

    相对 ``-I`` 按条目 ``directory`` 解析（与编译器语义一致）。

    Args:
        compile_db (Path): compile_commands.json 路径。
        root (Path): 项目根目录。
        skipped (tuple[Path, ...]): 不参与头文件过滤的构建目录。

    Returns:
        list[str]: 目录相对项目根的路径（``/`` 分隔、去重、保持首次出现顺序）。
    """
    entries = load_entries(compile_db)
    if entries is None:
        return []

    def _resolve(path: Path) -> Path:
        """尽力把路径解析成绝对真实路径；失败时退回原路径。"""
        try:
            return path.resolve()
        except (OSError, ValueError):
            # 数据库里的 -I 值来自外部工具，可能含 NUL 等非法字符
            # （ValueError）：退回原路径，后续 is_dir() 会按不存在跳过。
            return path

    root_resolved = _resolve(Path(root))
    skipped_resolved = tuple(_resolve(Path(item)) for item in skipped)
    result: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        arguments = entry_arguments(entry)
        if arguments is None:
            continue
        base = entry_directory(entry, compile_db)
        index = 0
        while index < len(arguments):
            argument = arguments[index]
            value = None
            if argument == "-I" and index + 1 < len(arguments):
                value = arguments[index + 1]
                index += 2
            elif (isinstance(argument, str) and argument.startswith("-I")
                  and len(argument) > 2):
                value = argument[2:]
                index += 1
            else:
                index += 1
                continue
            candidate = Path(str(value))
            if not candidate.is_absolute():
                candidate = base / candidate
            candidate = _resolve(candidate)
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            if not candidate.is_dir():
                continue
            if candidate == root_resolved:
                continue
            try:
                relative = candidate.relative_to(root_resolved)
            except ValueError:
                continue
            if any(candidate == item or item in candidate.parents
                   for item in skipped_resolved):
                continue
            text = relative.as_posix()
            if text in ("", "."):
                continue
            result.append(text)
    return result


def tidy_header_filter(sources: list[str], root: Path | None = None,
                       include_dirs: list[str] | None = None) -> str:
    """根据项目源码/头文件目录生成 HeaderFilterRegex（报告与 dry-run 共用）。

    clang-tidy 的 HeaderFilterRegex 只影响头文件诊断；生成规则与项目文档
    推荐的 ``^(./|../)*(src|include)/...`` 一致，避免把第三方头文件带进来。

    编译数据库里的 ``-I`` 通常是绝对路径（CMake 生成的就是），clang-tidy
    对头文件的诊断也会打印绝对路径；只匹配相对路径会让这些诊断被静默丢弃。
    给出 ``root`` 时同时接受"项目根绝对路径前缀 + 源码目录"，仍然只放行
    项目自己的头文件（``/usr/include``、框架/第三方头不匹配）。

    ``include_dirs`` 用于补充 ``project.sources`` 之外的头部目录（通常由
    :func:`_project_include_dirs` 从编译数据库的项目内 ``-I`` 推导）；给出
    ``root`` 时还会纳入项目根下按惯例存在的 ``include``/``inc`` 目录，使
    ``sources = ["src"]`` 的标准 CMake 布局也能报告头文件诊断。

    每个目录先做词法归一化（去掉 ``./``、``..`` 与重复/尾随分隔符）再转成
    正则片段：``sources = ["./src"]``、``["src/gen/../src"]`` 等等价写法
    必须与 ``["src"]`` 生成同一份过滤范围，否则 clang-tidy 打印的
    ``src/foo.h`` 诊断会被静默丢弃。绝对路径目录（项目根之外的共享源码树）
    额外补上前导分隔符，让绝对诊断路径也能匹配。

    Args:
        sources (list[str]): ``project.sources``。
        root (Path | None): 项目根目录；None 时只按相对路径匹配。
        include_dirs (list[str] | None): 额外的项目内头文件目录（绝对路径或
            相对项目根）；None 表示不补充。

    Returns:
        str: 头文件过滤正则；源码目录为 ``.``/空时退回 ``.*``。
    """
    if not sources or any(item in (".", "./") for item in sources):
        return ".*"
    names: list[str] = []

    def _add(name_text: str) -> None:
        """把一个目录名归一化、转成正则片段并去重加入结果。"""
        normalized = posixpath.normpath(str(name_text).replace("\\", "/"))
        if normalized in ("", "."):
            return
        name = _path_regex(normalized)
        if not name:
            return
        if normalized.startswith("/"):
            # _path_regex 会去掉首尾空段；POSIX 绝对路径要显式补回分隔符。
            name = _PATH_SEP + name
        if name not in names:
            names.append(name)

    for item in sources:
        _add(item)
    for item in include_dirs or ():
        _add(str(item))
    if root is not None:
        # 惯例目录：默认 `sources = ["src"]` 的工程把公开头文件放在
        # include/（部分工程用 inc/）；只有目录真实存在才纳入。
        for convention in ("include", "inc"):
            if (root / convention).is_dir():
                _add(convention)
    if not names:
        return ".*"
    prefixes = [r"\." + _PATH_SEP, r"\.\." + _PATH_SEP]
    if root is not None:
        root_text = str(root)
        root_regex = _path_regex(root_text)
        if root_text.replace("\\", "/").startswith("/"):
            # POSIX 绝对根以分隔符开头（"/tmp/proj"）；_path_regex 去掉首尾
            # 空段后要显式补回，否则无法从行首的 "/" 开始匹配。
            root_regex = _PATH_SEP + root_regex
        if root_regex and root_regex != _PATH_SEP:
            prefixes.insert(0, root_regex + _PATH_SEP)
    # 只能用 POSIX ERE 语法：clang-tidy 用 llvm::Regex 匹配 HeaderFilterRegex，
    # 不支持 (?:...) 非捕获组；写成非捕获组会被当成字面量而整条正则失配
    # （头文件诊断又被静默吞掉）。因此这里保留捕获组。
    return (r"^(" + "|".join(prefixes) + r")*(" + "|".join(names)
            + r")" + _PATH_SEP + r"([^.]|\.[^./\\])")


def _generated_tidy_config(cfg: Config,
                           compile_db: Path | None = None) -> tuple[dict, str]:
    """生成传给 clang-tidy 的配置和它的 JSON 文本。

    配置完全来自 cxx_tools.audit 自己的 groups，不读取项目 .clang-tidy；
    调用方（:func:`run_tidy`）把 JSON 文本写进**系统临时目录**的独立文件，
    再用 ``--config-file=<path>`` 传给 clang-tidy，不落盘到用户项目目录。
    不能用内联 ``--config=<JSON>``：Windows 上 clang-tidy 常是 npm 安装的
    ``.cmd``/``.bat`` 启动器，经 ``cmd.exe`` 解析时无法按 CRT 规则还原
    JSON 里的双引号/反斜杠，整条命令行会被拆坏（实测 rc=255「文件名、目录
    名或卷标语法不正确」，检查根本没执行）。``--config-file`` 只传一个普通
    文件路径，含空格的 ``Program Files`` 路径也能被 batch 引号化正确处理。

    给出 ``compile_db`` 时把数据库里项目内的 ``-I`` 目录纳入
    HeaderFilterRegex，避免 ``sources`` 未覆盖的头文件诊断被静默丢弃。

    Args:
        cfg (Config): 完整配置对象。
        compile_db (Path | None): 实际使用的编译数据库；None 表示只按源码目录
            与惯例头文件目录生成过滤。

    Returns:
        tuple[dict, str]: 配置字典，以及要写入 ``--config-file`` 的 JSON 文本。
    """
    checks = tidy_checks(cfg.tidy.groups)
    include_dirs = (
        _project_include_dirs(compile_db, cfg.project.root, _skipped_dirs(cfg))
        if compile_db is not None else [])
    config = {
        "Checks": ",".join(checks),
        "HeaderFilterRegex": tidy_header_filter(
            cfg.project.sources, cfg.project.root, include_dirs),
        "SystemHeaders": False,
    }
    return config, json.dumps(config, ensure_ascii=False,
                              separators=(",", ":"))


def _write_tidy_config_file(config_text: str) -> Path:
    """把 clang-tidy 配置写成系统临时目录下的 JSON 文件。

    用 ``mkstemp`` 排他创建（并发运行不会互相覆盖），UTF-8 写出；返回路径
    供 ``--config-file=`` 使用，调用方负责在运行结束后删除。

    Args:
        config_text (str): ``json.dumps`` 生成的配置文本。

    Returns:
        Path: 临时配置文件路径。

    Raises:
        OSError: 创建或写入临时文件失败。
    """
    handle, name = tempfile.mkstemp(
        prefix="cxx-audit-clang-tidy-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(config_text)
            stream.write("\n")
    except BaseException:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise
    return Path(name)


def _remove_tidy_config_file(path: Path) -> None:
    """删除临时 clang-tidy 配置文件；失败不能掩盖检查结果。

    Windows 上文件可能被杀毒/索引器瞬时占用（``WinError 32``）：有限重试后
    放弃，残留文件交给系统临时目录清理。这里绝不向外抛异常——检查已经跑完，
    清理失败不应把正常结果变成 traceback。

    Args:
        path (Path): 要删除的临时配置文件。
    """
    for attempt in range(5):
        try:
            path.unlink()
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 4:
                return
            time.sleep(0.05 * (attempt + 1))


def resolve_clang_tidy(cfg: Config) -> str:
    """按 ``[tidy].clang_tidy`` 候选顺序探测 clang-tidy。

    候选来自配置解析：字符串配置是单元素列表，数组配置按书写顺序探测。
    预检（registry）和运行期（:func:`run_tidy`）共用这一份解析，避免
    "预检说能找到、运行时说找不到"。探测复用公共层的
    :func:`cxx_tools.common.tools.resolve_tool`，异常类型与文案留在 audit。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        str: 第一个可用可执行文件路径。

    Raises:
        ConfigError: 所有候选都不在 PATH 中；错误信息列出已试候选。
    """
    return require_tool_candidates(
        cfg.tidy.clang_tidy, "clang-tidy", ConfigError,
        hint="（可写版本化命令名如 clang-tidy-17，或在 [tidy].clang_tidy "
             "用数组按序探测）")


# clang-tidy 诊断解析、框架头判定与"版本/框架不兼容"建议的实现集中在
# common.compile_db.tidy（standardize 用同一份）；本模块只提供按检查结果
# 列表取建议的工具适配与私有名转发。
def _prepare_tidy_compile_db(
        compile_db: Path, extra_args: list[str],
        cfg: Config) -> tuple[Path, list[str], list[str]]:
    """为 clang-tidy 清洗编译数据库，并准备平台兼容的额外参数。

    qmake/gcc 工程生成的编译数据库不能原样交给 clang-tidy：

    1. **PCH 引用**：``precompile_header`` 会给每条命令追加
       ``-include <TARGET>``（POSIX qmake）或 ``-include release/pch.h``
       （Windows win32-g++，同级有 ``pch.h.gch``）；clang 不认 gcc 的
       ``.gch`` 机制，会对每个文件报 file not found。判定保守（见
       :func:`cxx_tools.common.compile_db.tidy.is_pch_include`），真实存在的头文件
       不会被删除。POSIX 与 Windows 都要清洗。
    2. **GCC 私有参数**：``-mthreads``、``-Wa,...`` 等 clang 不认识的参数会让
       clang-tidy 直接拒绝整份编译命令；同样不按平台分流。
    3. **MinGW target**（仅 Windows）：clang-tidy 默认 target 是 MSVC ABI，
       而 qmake 工程用 MinGW libstdc++；从数据库检测 MinGW/GCC 编译器后追加
       ``--target``（能推出 MinGW 根时再追加 ``--gcc-toolchain``）。用户
       ``[tidy] extra_args`` 里已显式给出的参数不重复追加。

    清洗后的数据库写到 ``<数据库目录>/clang-tidy-db/compile_commands.json``，
    原始文件不动；没有需要清洗的条目且未检测到 MinGW 编译器时直接返回原数据库
    （POSIX 上无副作用；Windows 检测到 MinGW 时仍会写清洗副本）。

    Args:
        compile_db (Path): 原始 compile_commands.json。
        extra_args (list[str]): 用户配置的 clang-tidy 额外参数。
        cfg (Config): 完整配置对象（读取 ``project.target``）。

    Returns:
        tuple[Path, list[str], list[str]]: 实际使用的数据库、自动追加的
        clang-tidy 参数，以及写入报告的可读提示。
    """
    notes: list[str] = []
    entries = load_entries(compile_db)
    if entries is None:
        return compile_db, [], notes

    prepared, changed, compilers = clean_database_entries(
        entries, compile_db, cfg.project.target)

    mingw = None
    if host.is_windows():
        mingw = next((item for item in compilers if is_mingw_compiler(item)),
                     None)
    extra: list[str] = []
    if mingw is not None:
        extra = tidy_target_arguments(mingw, extra_args)

    if not changed and mingw is None:
        return compile_db, extra, notes

    target_dir = compile_db.parent / "clang-tidy-db"
    prepared_path = target_dir / DB_FILENAME
    try:
        write_database(prepared_path, prepared)
    except OSError:
        notes.append(
            "WARNING: 无法写出清洗后的编译数据库（{0}），将直接使用原数据库；"
            "若 tidy 报 clang-diagnostic-error，请检查构建参数".format(
                target_dir))
        return compile_db, extra, notes
    if changed:
        notes.append(
            "已为 clang-tidy 清洗编译数据库：剔除 GCC 专属参数与 qmake PCH "
            "-include 引用（{0}）".format(prepared_path))
    if mingw is not None:
        notes.append(
            "检测到 MinGW/GCC 编译器，已为 clang-tidy 追加兼容参数：{0}".format(
                " ".join(extra) or "（无）"))
    return prepared_path, extra, notes


def _limit_to_database(files: list[Path], compile_db: Path):
    """只保留编译数据库登记过的 TU，并统计被跳过的文件数。

    Args:
        files (list[Path]): 候选 C/C++ 源文件。
        compile_db (Path): 编译数据库路径。

    Returns:
        tuple[list[Path], int]: 选中文件与无编译命令而跳过的文件数。
    """
    db_files = database_source_files(compile_db)
    if db_files is None:
        return files, 0
    selected = []
    skipped = 0
    for path in files:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in db_files:
            selected.append(path)
        else:
            skipped += 1
    return selected, skipped


def _write_tidy_report(cfg: Config, report: Path, files: list[Path],
                       groups: list[str], skipped_files: int,
                       generated: dict, mingw_args: list[str],
                       db_notes: list[str], advice: str,
                       outputs: list[tuple[Path, CommandResult]]):
    """把 clang-tidy 运行头、诊断与建议写入报告。

    Args:
        cfg (Config): 完整配置对象。
        report (Path): 报告路径。
        files (list[Path]): 实际检查的文件。
        groups (list[str]): 启用的检查组。
        skipped_files (int): 因无编译命令跳过的文件数。
        generated (dict): 生成的 clang-tidy 配置。
        mingw_args (list[str]): 自动追加的 MinGW 参数。
        db_notes (list[str]): 编译数据库提示。
        advice (str): 框架头兼容建议；空串表示无。
        outputs (list[tuple[Path, CommandResult]]): 文件与命令结果。
    """
    with report.open("w", encoding="utf-8") as fh:
        fh.write("# clang-tidy\n")
        fh.write(
            "# 文件: {0}  组: {1}  编译库外跳过: {2}\n".format(
                len(files), ",".join(groups) or "（无）", skipped_files))
        fh.write("# 检查: {0}\n".format(generated["Checks"]))
        fh.write("# HeaderFilterRegex: {0}\n".format(
            generated["HeaderFilterRegex"]))
        if mingw_args:
            fh.write("# MinGW 兼容参数: {0}\n".format(" ".join(mingw_args)))
        for note in db_notes:
            fh.write("# {0}\n".format(note))
        if advice:
            fh.write("# 建议: {0}\n".format(advice))
        fh.write("\n")
        for path, result in sorted(outputs, key=lambda x: str(x[0])):
            fh.write(f"## {display_path(path, cfg.project.root)}  "
                     f"[exit={result.returncode}]\n")
            fh.write((result.output or "（无诊断）") + "\n\n")


def _count_tidy_diagnostics(outputs: list[tuple[Path, CommandResult]]):
    """统计诊断头行数与失败命令数。

    只统计 ``file:line:col: error:/warning:`` 形式的诊断头行：告警里打印的
    源码上下文行可能包含 ``error:``/``warning:`` 字样（注释、字符串字面量），
    按子串统计会把它们虚增成诊断，导致 ``fail_on_warnings=false`` 时假失败。
    ``note:`` 行是诊断附注，不单独计数。

    Args:
        outputs (list[tuple[Path, CommandResult]]): 文件与命令结果。

    Returns:
        tuple[int, int, int]: ``(errors, warnings, failed_commands)``。
    """
    errors = 0
    warnings = 0
    failed_commands = 0
    for _, result in outputs:
        if not result.ok:
            failed_commands += 1
        for line in result.output.splitlines():
            match = _TIDY_DIAGNOSTIC.match(line)
            if match is None:
                continue
            if match.group(1) == "error":
                errors += 1
            else:
                warnings += 1
    return errors, warnings, failed_commands


def _tidy_summary(files: list[Path], skipped_files: int,
                  errors: int, warnings: int, failed_commands: int,
                  db_notes: list[str], advice: str) -> str:
    """生成检查摘要，包含跳过、失败命令与兼容性提示。

    Args:
        files (list[Path]): 实际检查的文件。
        skipped_files (int): 因无编译命令跳过的文件数。
        errors (int): error 行数。
        warnings (int): warning 行数。
        failed_commands (int): 失败命令数。
        db_notes (list[str]): 编译数据库提示。
        advice (str): 框架头兼容建议；空串表示无。

    Returns:
        str: 单行摘要。
    """
    summary = f"{len(files)} 个文件，{errors} 个错误，{warnings} 个警告"
    if skipped_files:
        summary += f"，跳过 {skipped_files} 个无编译命令的文件"
    if failed_commands:
        summary += f"，{failed_commands} 条命令失败"
    if any(note.startswith("WARNING") for note in db_notes):
        summary += "，编译数据库 WARNING（详见报告）"
    if advice:
        summary += "，疑似 clang 版本/框架不兼容（建议见报告）"
    return summary


_ACTIVE_LOCK = threading.Lock()
_ACTIVE_TIDY_PROCESSES: set[subprocess.Popen] = set()


def _register_tidy_process(process: subprocess.Popen) -> None:
    """登记正在运行的 clang-tidy 进程，供主线程中断时取消。"""
    with _ACTIVE_LOCK:
        _ACTIVE_TIDY_PROCESSES.add(process)


def _unregister_tidy_process(process: subprocess.Popen) -> None:
    """注销已结束的 clang-tidy 进程。"""
    with _ACTIVE_LOCK:
        _ACTIVE_TIDY_PROCESSES.discard(process)


def _terminate_tidy_process(process: subprocess.Popen) -> None:
    """结束一个在跑的 clang-tidy 进程。

    子进程以独立进程组启动（与公共层 run_command 一致），POSIX 上按进程组
    发 SIGTERM，包装脚本拉起的孙进程一并收掉；Windows 上只结束直接子进程。
    """
    if process.poll() is not None:
        return
    try:
        if host.is_windows():
            process.kill()
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            process.kill()
        except OSError:
            pass


def _cancelled_result(command: list[str]) -> CommandResult:
    """构造"因 Ctrl-C 取消、未执行"的命令结果。"""
    return CommandResult(list(command), 130, "", "[cancelled]", 0.0)


def _cancel_running_tidy(cancel_event: threading.Event) -> None:
    """置位取消信号并结束所有正在运行的 clang-tidy 进程。

    Args:
        cancel_event (threading.Event): 取消信号；置位后 worker 不再启动新进程。
    """
    cancel_event.set()
    with _ACTIVE_LOCK:
        running = list(_ACTIVE_TIDY_PROCESSES)
    for process in running:
        _terminate_tidy_process(process)


def _run_tidy_command(command: list[str], cwd: Path,
                      cancel_event: threading.Event | None = None,
                      timeout: int | None = None) -> CommandResult:
    """执行单个 clang-tidy 命令，支持 Ctrl-C 取消与超时。

    公共层 ``run_command`` 无法从 worker 线程取消：KeyboardInterrupt 只打断
    主线程的等待，子进程要等自己结束。这里用 Popen 管理进程并登记到模块级
    集合，主线程被中断后可以立刻结束所有在跑的 clang-tidy，Ctrl-C 不再被
    最慢的任务拖住。

    超时口径与公共层一致：超时返回码 124，stderr 追加 ``[timeout]``，并结束
    整个进程组（脚本拉起的孙进程一并收掉），避免分析器挂起时 audit 永久阻塞。

    Windows 的批处理启动器（.bat/.cmd）引号/进程树处理由公共层负责，这里
    退回 ``run_command``（后者自带同样的超时语义）。

    Args:
        command (list[str]): 命令及参数。
        cwd (Path): 工作目录。
        cancel_event (threading.Event | None): 取消信号；已置位时不再启动。
        timeout (int | None): 超时秒数；None 表示不超时。

    Returns:
        CommandResult: 命令结果；取消后启动的命令退出码为 130，超时为 124。
    """
    if host.is_windows():
        return run_command(command, cwd=cwd, timeout=timeout)
    if cancel_event is not None and cancel_event.is_set():
        return _cancelled_result(command)
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command, cwd=str(cwd), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        return CommandResult(list(command), 127, "",
                             "[command not found] {0}".format(exc), 0.0)
    _register_tidy_process(process)
    timed_out = False
    try:
        if cancel_event is not None and cancel_event.is_set():
            # 注册之后中断信号才到达：自己收掉，避免进程残留。
            _terminate_tidy_process(process)
        try:
            raw_stdout, raw_stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            raw_stdout = exc.stdout or b""
            raw_stderr = exc.stderr or b""
            # 先按进程组 SIGTERM；仍有残留时 communicate 会再次超时，再强杀。
            _terminate_tidy_process(process)
            try:
                extra_stdout, extra_stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
            else:
                raw_stdout = extra_stdout or raw_stdout
                raw_stderr = extra_stderr or raw_stderr
    finally:
        _unregister_tidy_process(process)
    if timed_out:
        message = (host.decode_output(raw_stderr or b"")
                   + "\n[timeout]").strip()
        return CommandResult(
            list(command), EXIT_TIMEOUT,
            host.decode_output(raw_stdout or b""), message,
            time.monotonic() - started)
    return CommandResult(
        list(command), process.returncode,
        host.decode_output(raw_stdout or b""),
        host.decode_output(raw_stderr or b""),
        time.monotonic() - started)


def run_tidy(cfg: Config) -> CheckResult:
    """按 cxx_tools.audit 的组开关生成配置并运行 clang-tidy。

    不读取、不修改项目根目录的 .clang-tidy；检查集合来自
    ``cfg.tidy.groups``，生成配置写入系统临时目录的 JSON 文件后通过
    ``--config-file=`` 传给 clang-tidy（Windows 的 ``.cmd``/``.bat``
    启动器无法可靠传递内联 ``--config=<JSON>``），运行结束即删除。项目和
    cxx_tools.ci 的 tidy 文件因此不会影响审计结果。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；工具缺失、命令失败或诊断超阈值时失败。
    """
    report = cfg.tidy.report
    # 运行期二次防御：报告路径必须仍在项目根内且不覆盖源码（与预检同一
    # 实现）。
    check_write_file(cfg.project.root, report, "tidy.report",
                     cfg.reports.dir)
    ensure_dir(report.parent)
    if not any(cfg.tidy.groups.values()):
        # 没有任何组打开时，不能让 clang-tidy 在空检查集上静默通过。
        return error_result(
            report, "tidy", "clang-tidy",
            "tidy.groups must enable at least one group")
    try:
        clang_tidy = resolve_clang_tidy(cfg)
    except ConfigError as exc:
        return error_result(report, "tidy", "clang-tidy", str(exc))
    build = Builder(cfg)
    try:
        compile_db = build.ensure_compile_commands()
    except BuildError as exc:
        return error_result(report, "tidy", "clang-tidy", str(exc))
    # 数据库校验/回退/新鲜度提示要落进报告：用户需要知道本次用的是原生
    # 解析器还是既有数据库。
    db_notes = list(build.compile_db_notes)

    roots = iter_sources(cfg.project.root, cfg.project.sources, cfg.project.excludes)
    files = [p for p in roots if p.suffix.lower() in TRANSLATION_UNIT_SUFFIXES]
    if not files:
        return error_result(report, "tidy", "clang-tidy", "没有找到 C/C++ 源文件")

    # 只对编译数据库里登记过的 TU 运行 clang-tidy。不在数据库里的文件通常意味着
    # 本次构建不编译它（其他平台/未启用的可选源文件）：clang-tidy -p 找不到对应
    # 编译命令时会退回猜测参数，产生 clang-diagnostic-error 之类的假诊断，还会
    # 把统计数虚高。
    candidate_count = len(files)
    files, skipped_files = _limit_to_database(files, compile_db)
    if not files:
        return error_result(
            report, "tidy", "clang-tidy",
            "compile_commands 中没有可审计的 TU"
            f"（{candidate_count} 个源文件均无编译命令）")

    compile_db, mingw_args, prepare_notes = _prepare_tidy_compile_db(
        compile_db, cfg.tidy.extra_args, cfg)
    db_notes.extend(prepare_notes)
    generated, config_text = _generated_tidy_config(cfg, compile_db)
    # 配置写进系统临时目录的 JSON 文件，用 --config-file 传给 clang-tidy：
    # 内联 --config=<JSON> 在 Windows 的 .cmd/.bat 启动器（npm 安装的
    # clang-tidy 就是这种）下会被 cmd.exe 拆坏——JSON 里的双引号/反斜杠
    # 无法按 CRT 规则还原，命令以 rc=255 失败且检查根本没执行。
    config_file = _write_tidy_config_file(config_text)
    try:
        base = [
            # 用 PATH 解析后的实际路径，而不是配置里的裸命令名：Windows 的
            # CreateProcess 不按 PATHEXT 解析 .bat/.cmd 包装（npm 安装的
            # clang-tidy 就是这种），裸名可能被解析到同名的其它可执行文件上。
            # 候选列表已在上面按序探测，这里直接用第一个可用的路径。
            clang_tidy,
            "-p", str(compile_db.parent),
            "--quiet",
            # 单个普通路径参数：含空格的 Program Files 路径由 run_command
            # 的 batch 引号化正确处理，不会出现内联 JSON 的引号/反斜杠问题。
            "--config-file=" + str(config_file),
        ]
        base.extend(mingw_args)
        base.extend(cfg.tidy.extra_args)

        cancel_event = threading.Event()

        def _one(path: Path) -> tuple[Path, CommandResult]:
            """执行单个文件的 clang-tidy 检查。"""
            cmd = base + [str(path)]
            return path, _run_tidy_command(
                cmd, cwd=cfg.project.root, cancel_event=cancel_event,
                timeout=cfg.project.timeout_sec)

        outputs: list[tuple[Path, CommandResult]] = []
        pool = ThreadPoolExecutor(max_workers=cfg.project.jobs)
        futures = [pool.submit(_one, p) for p in files]
        try:
            for fut in as_completed(futures):
                outputs.append(fut.result())
        except KeyboardInterrupt:
            # 不等待最慢的任务：先取消排队任务、结束所有在跑的 clang-tidy
            # 进程树，再把中断交回 cli（打印 interrupted 并退出 130）。
            _cancel_running_tidy(cancel_event)
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)

        # clang-tidy 21/22 在 Checks 只剩 clang-diagnostic-* 时会拒绝运行并
        # 打印整段 usage。上面已用占位检查规避；这里兜底：把同类失败翻译成
        # 可操作的错误，而不是把 usage 文本当诊断写进报告。
        no_checks = [result for _path, result in outputs
                     if "no checks enabled" in (result.output or "")]
        if no_checks:
            return error_result(
                report, "tidy", "clang-tidy",
                "clang-tidy 无法运行当前检查集（no checks enabled）："
                "当前工具版本不认 [tidy.groups] 展开出的检查项。\n"
                "请确认 clang-tidy 版本与检查项匹配；clang-tidy 21+ 上只启用 "
                "compiler_warnings 组时还需要至少一个其它检查组同时启用。")

        groups = [name for name, enabled in cfg.tidy.groups.items() if enabled]
        # 版本/框架不兼容的定向建议：只有错误集中在系统/框架头且属于
        # parse/undeclared 类才给出，普通源码错误不会命中。
        advice = framework_header_advice(
            (result.output or "" for _path, result in outputs),
            cfg.project.root)
        _write_tidy_report(cfg, report, files, groups, skipped_files,
                           generated, mingw_args, db_notes, advice, outputs)
        errors, warnings, failed_commands = _count_tidy_diagnostics(outputs)

        diagnostics_ok = (errors == 0
                          and (warnings == 0 or not cfg.tidy.fail_on_warnings))
        ok = bool(outputs) and failed_commands == 0 and diagnostics_ok
        summary = _tidy_summary(files, skipped_files, errors, warnings,
                                failed_commands, db_notes, advice)
        details = list(db_notes)
        if advice:
            details.append("建议: " + advice)
        return CheckResult("tidy", report, ok, summary,
                           details="\n".join(details))
    finally:
        # 运行结束（含异常/中断/提前返回）必须删除临时配置文件。
        _remove_tidy_config_file(config_file)
