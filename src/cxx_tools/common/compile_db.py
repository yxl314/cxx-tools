# -*- coding: utf-8 -*-
"""编译数据库（compile_commands.json）的公共实现。

audit 与 standardize 两个工具都要读写、校验、生成 compile_commands.json，
并判断它是否已经过期。这里集中两者真正通用的能力：

* 条目解析（``arguments``/``command``）、include 目录提取、条目校验；
* latin-1 乱码检测（外部工具按非 UTF-8 解码路径的产物）；
* ``make -n -B`` 干跑日志解析（严格/宽松两种条目口径）与原生生成；
* clang-tidy 数据库清洗：剔除 GCC 私有参数与 qmake PCH ``-include``；
* 数据库写入、查找、启动生成工具前的 make 名字解析；
* 数据库新鲜度判断与人类可读的过期提示。

工具特有的编排（何时校验、何时生成、错误如何呈现、用哪个外部生成器）
留在各工具模块；本模块不 import 任何工具代码，只依赖 ``common`` 内的
host/paths/process。

外部工具（compiledb 等）生成的数据库可能包含编码损坏的路径，或指向不存在
的文件/头文件目录。clang-tidy 拿到坏数据库时只会对每个文件重复报
"file not found"，排障方向容易被误导成"clang 版本不兼容"。因此使用数据库
之前先做健全性校验；校验失败时由 :func:`parse_make_dry_run` /
:func:`parse_make_compile_commands` 直接按 UTF-8 解析 ``make -n -B`` 日志
重新生成，不再经过外部工具的非 UTF-8 解码。

本模块只做纯数据读写与解析，不主动执行命令：``make`` 由调用方运行后把
输出文本传进来（或经 :func:`generate_native_database` 注入的运行函数执行），
测试因此不需要真实构建。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import os
import re
from pathlib import Path

from . import host
from .paths import is_absolute_path
from .process import CommandResult, split_args


# 编译数据库的标准文件名。
DB_FILENAME = "compile_commands.json"

# 单条数据库最多报多少个问题：坏数据库往往每条都坏，全部列出来会淹没终端。
PROBLEM_LIMIT = 5

# C/C++ 源文件后缀：两个工具的源码发现与编译数据库解析共用这份清单。
SOURCE_SUFFIXES = frozenset((
    ".c", ".cc", ".cpp", ".cxx",
    ".h", ".hh", ".hpp", ".hxx",
))

# clang-tidy 只处理翻译单元；头文件由包含它的翻译单元带入。
TRANSLATION_UNIT_SUFFIXES = frozenset((".c", ".cc", ".cpp", ".cxx"))

# pip 装的 clang-tidy 是 MSVC 目标构建；Windows 上混用 MinGW 的编译数据库时
# 需要补一个 GNU 目标，让 clang 按 libstdc++ 解析（见 tidy_target_arguments）。
TIDY_TARGET_ARGUMENT = "--extra-arg=--target=x86_64-w64-windows-gnu"

# CMake 导出编译数据库所需的参数。
CMAKE_EXPORT_ARGUMENT = "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"


# ---- latin-1 乱码检测 ----
#
# UTF-8 多字节序列被按 latin-1 解码后会落在这些区间，形成
# "æ¡\x8cé\x9d¢" 一类乱码。单个带重音字符（Café）是合法的，因此：
#   * 出现 C1 控制字符（0x80-0x9F）直接判定损坏；
#   * 0xA0-0xBF 连续两个及以上（UTF-8 续字节被解码的典型特征）判定损坏；
#   * 0xC2/0xC3 后紧跟高位字符（UTF-8 双字节字符被解码）判定损坏；
#   * U+FFFD 说明解码时已发生替换，同样判定损坏。
_MOJIBAKE_C1_MAX = 0x9F
_MOJIBAKE_CONTINUATION_LOW = 0xA0
_MOJIBAKE_CONTINUATION_HIGH = 0xBF
_MOJIBAKE_CONTINUATION_MIN = 2
_MOJIBAKE_DOUBLE_BYTE_LEADS = (0xC2, 0xC3)


def looks_like_mojibake(text: str) -> bool:
    """判断文本是否带有 latin-1 乱码特征。

    只看字符分布，不猜原文编码：错按 latin-1 解码的 UTF-8 多字节序列会留下
    C1 控制字符与连续的 0xA0-0xBF 续字节字符，正常路径几乎不会出现。

    Args:
        text (object): 待检查的值；非字符串返回 False。

    Returns:
        bool: 疑似乱码时返回 True。
    """
    if not isinstance(text, str):
        return False
    continuation = 0
    previous = 0
    for character in text:
        code = ord(character)
        if code == 0xFFFD:
            return True
        if 0x80 <= code <= _MOJIBAKE_C1_MAX:
            return True
        if _MOJIBAKE_CONTINUATION_LOW <= code <= _MOJIBAKE_CONTINUATION_HIGH:
            continuation += 1
            if continuation >= _MOJIBAKE_CONTINUATION_MIN:
                return True
        else:
            continuation = 0
        if previous in _MOJIBAKE_DOUBLE_BYTE_LEADS and code >= 0x80:
            return True
        previous = code
    return False


# ---- 条目解析 ----

# 编译参数里的头文件目录开关；分开写（``-I dir``）与粘连写（``-Idir``）都支持。
_INCLUDE_ARGUMENT_PREFIXES = ("-I", "-isystem", "-iquote", "-idirafter")


def entry_arguments(entry: dict) -> list[str] | None:
    """返回编译数据库条目的参数列表。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Returns:
        list[str] | None: 参数列表；无法解析时返回 None。
    """
    if not isinstance(entry, dict):
        return None
    arguments = entry.get("arguments")
    if isinstance(arguments, list) and arguments:
        return [str(item) for item in arguments]
    command = entry.get("command")
    if isinstance(command, str) and command.strip():
        return split_args(command)
    return None


def entry_include_dirs(arguments: list[str]) -> list[str]:
    """从编译参数里提取 ``-I``/``-isystem`` 等头文件目录。

    Args:
        arguments (list[str]): 编译命令参数列表。

    Returns:
        list[str]: 头文件目录原始值（可能是相对路径）。
    """
    directories: list[str] = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if (isinstance(argument, str)
                and argument in _INCLUDE_ARGUMENT_PREFIXES
                and index + 1 < len(arguments)):
            directories.append(arguments[index + 1])
            index += 2
            continue
        if isinstance(argument, str):
            for prefix in _INCLUDE_ARGUMENT_PREFIXES:
                if argument.startswith(prefix) and len(argument) > len(prefix):
                    directories.append(argument[len(prefix):])
                    break
        index += 1
    return directories


def _resolve_path(base: Path, value: str) -> Path:
    """解析数据库里的路径。

    Args:
        base (Path): 条目 ``directory``（或数据库所在目录）。
        value (str): 路径原始值。

    Returns:
        Path: 绝对路径或相对 ``base`` 拼接后的路径。
    """
    path = Path(value)
    if path.is_absolute():
        return path
    return base / path


def entry_directory(entry: dict, database: Path) -> Path:
    """返回编译数据库条目解析路径时使用的工作目录。

    条目带 ``directory`` 时用它（相对值按当前工作目录绝对化并解析符号链接），
    否则按数据库所在目录。条目缺 ``directory`` 是数据库结构问题，clang-tidy
    会退回猜测参数，校验层会另外报出。

    Args:
        entry (dict): compile_commands.json 的单条记录。
        database (Path): 数据库路径；条目没有 ``directory`` 时按它所在目录。

    Returns:
        Path: 工作目录。
    """
    raw = entry.get("directory") if isinstance(entry, dict) else None
    if isinstance(raw, str) and raw.strip():
        path = Path(raw)
        if not path.is_absolute():
            path = Path(os.path.abspath(str(path)))
        try:
            return path.resolve()
        except OSError:
            return path
    return Path(database).parent


def _entry_text_parts(entry: dict):
    """逐项产出条目里可能含路径/命令的字符串，供乱码检查。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Yields:
        str: 待检查文本。
    """
    for key in ("directory", "file", "command", "output"):
        value = entry.get(key)
        if isinstance(value, str):
            yield value
    arguments = entry.get("arguments")
    if isinstance(arguments, list):
        for item in arguments:
            if isinstance(item, str):
                yield item


def entry_is_encoding_damaged(entry: dict) -> bool:
    """判断一条数据库记录的路径/命令是否疑似编码损坏。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Returns:
        bool: 路径、命令、参数或 include 目录带 latin-1 乱码特征时返回 True。
    """
    if not isinstance(entry, dict):
        return False
    if any(looks_like_mojibake(text) for text in _entry_text_parts(entry)):
        return True
    arguments = entry_arguments(entry) or []
    if any(looks_like_mojibake(argument) for argument in arguments):
        return True
    return any(looks_like_mojibake(directory)
               for directory in entry_include_dirs(arguments))


# ---- 读写与查找 ----


def load_entries(path: Path) -> list | None:
    """读取 compile_commands.json 的原始条目列表。

    Args:
        path (Path): 数据库路径。

    Returns:
        list | None: JSON 数组内容；文件不可读、不是 JSON 或不是数组时为 None。
    """
    try:
        # utf-8-sig：Windows 工具（PowerShell/记事本等）可能给 JSON 加 BOM，
        # json.loads 不接受 BOM 字符，但 UTF-8 BOM 本身是合法的文件头。
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        entries = json.loads(text)
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    return entries


def database_path(directory) -> Path:
    """返回目录下 compile_commands.json 的路径（不检查存在性）。

    Args:
        directory (str | Path): 数据库所在目录。

    Returns:
        Path: 数据库路径。
    """
    return Path(directory) / DB_FILENAME


def load_database(directory) -> list | None:
    """读取目录下的 compile_commands.json。

    Args:
        directory (str | Path | None): 数据库所在目录；None 时返回 None。

    Returns:
        list | None: 条目列表；不可用时为 None。
    """
    if directory is None:
        return None
    return load_entries(database_path(directory))


def write_database(path: Path, entries: list) -> None:
    """以 UTF-8 写出编译数据库（保留非 ASCII 字符、缩进 2）。

    Args:
        path (Path): 目标路径。
        entries (list): JSON 数组内容。

    Raises:
        OSError: 创建目录或写入失败。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        json.dump(entries, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def find_database(directories) -> str | None:
    """在候选目录里查找 compile_commands.json，返回所在目录。

    Args:
        directories (Iterable[str | Path]): 候选目录，按顺序优先。

    Returns:
        str | None: 数据库所在目录的绝对路径；都没找到时为 None。
    """
    seen = set()
    for directory in directories:
        if directory is None:
            continue
        absolute = os.path.abspath(str(directory))
        if absolute in seen:
            continue
        seen.add(absolute)
        if database_path(absolute).is_file():
            return absolute
    return None


def database_source_files(path: Path) -> set[Path] | None:
    """返回编译数据库里登记过的源文件集合。

    Args:
        path (Path): compile_commands.json 路径。

    Returns:
        set[Path] | None: 绝对路径集合；数据库无法读取/解析时为 None。
    """
    entries = load_entries(path)
    if entries is None:
        return None
    files: set[Path] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw = entry.get("file")
        if not raw:
            continue
        source = Path(str(raw))
        if not source.is_absolute():
            directory = entry.get("directory")
            if not directory:
                continue
            source = Path(str(directory)) / source
        try:
            files.add(source.resolve())
        except OSError:
            files.add(source)
    return files


# ---- 校验 ----

@dataclass
class DatabaseReport:
    """编译数据库健全性校验结果。

    Attributes:
        path (Path): 被校验的数据库路径。
        readable (bool): 文件可读且顶层是 JSON 数组。
        entries (int): 条目数量。
        encoding_damaged (bool): 任一路径/命令带 latin-1 乱码特征。
        problems (list[str]): 面向用户的问题描述（含条目序号）；有数量上限。
        missing_files (list[str]): 不存在的 ``file`` 样例（去重、最多 5 条）。
        missing_file_count (int): ``file`` 不存在的条目数。
        missing_include_dirs (list[str]): 缺失的 include 目录样例（去重）。
        missing_include_dir_count (int): 缺失的 include 目录数（去重）。
    """

    path: Path
    readable: bool = False
    entries: int = 0
    encoding_damaged: bool = False
    problems: list[str] = field(default_factory=list)
    missing_files: list[str] = field(default_factory=list)
    missing_file_count: int = 0
    missing_include_dirs: list[str] = field(default_factory=list)
    missing_include_dir_count: int = 0


def _append_sample(samples: list[str], value: str) -> None:
    """收集问题样例（去重 + 数量上限）。

    Args:
        samples (list[str]): 结果列表。
        value (str): 新样例。
    """
    if len(samples) < PROBLEM_LIMIT and value not in samples:
        samples.append(value)


def _truncate_problems(report: DatabaseReport) -> None:
    """把问题列表截到上限并追加说明。

    Args:
        report (DatabaseReport): 结果对象。
    """
    report.problems = report.problems[:PROBLEM_LIMIT]
    report.problems.append("（问题过多，仅列前 {0} 条）".format(PROBLEM_LIMIT))


def inspect_database(path: Path) -> DatabaseReport:
    """校验编译数据库并返回结构化报告。

    检查项：条目 ``file`` 存在、``-I``/``-isystem`` 等目录存在、路径/命令
    是否带 latin-1 乱码特征、条目是否缺 ``command``/``arguments``。空数据库
    不算损坏；``missing_files``/``missing_include_dirs`` 只作为样例收集，
    是否致命由各工具按自己的策略决定（audit 对显式数据库报配置错误，
    standardize 只告警并在编码损坏时回退重新生成）。

    Args:
        path (Path): compile_commands.json 路径。

    Returns:
        DatabaseReport: 校验结果。
    """
    path = Path(path)
    report = DatabaseReport(path)
    entries = load_entries(path)
    if entries is None:
        return report
    report.readable = True
    report.entries = len(entries)
    seen_include_dirs: set[str] = set()
    for index, entry in enumerate(entries):
        label = "第 {0} 条".format(index + 1)
        if not isinstance(entry, dict):
            report.problems.append("{0}不是 JSON 对象".format(label))
            if len(report.problems) >= PROBLEM_LIMIT:
                _truncate_problems(report)
                break
            continue
        base = entry_directory(entry, path)
        if entry_is_encoding_damaged(entry):
            report.encoding_damaged = True
            report.problems.append(
                "{0}的路径/命令疑似编码损坏（latin-1 乱码特征）".format(label))
        raw_file = entry.get("file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            report.problems.append("{0}缺少 file 字段".format(label))
        else:
            resolved = _resolve_path(base, raw_file)
            if not resolved.is_file():
                report.missing_file_count += 1
                _append_sample(report.missing_files, str(resolved))
                report.problems.append(
                    "{0}的 file 不存在：{1}".format(label, resolved))
        arguments = entry_arguments(entry)
        if arguments is None:
            # compile_commands 规范要求每条记录至少有一个非空的 command 或
            # arguments；两者都缺时 clang-tidy 对每个文件报难以定位的错误，
            # 这里按数据库结构问题提前拦下。
            report.problems.append(
                "{0}缺少 command 或非空 arguments".format(label))
        else:
            for include in entry_include_dirs(arguments):
                resolved = _resolve_path(base, include)
                if resolved.is_dir():
                    continue
                key = os.path.normcase(str(resolved))
                if key not in seen_include_dirs:
                    seen_include_dirs.add(key)
                    report.missing_include_dir_count += 1
                    _append_sample(report.missing_include_dirs, str(resolved))
                report.problems.append(
                    "{0} 的 -I/-isystem 目录不存在：{1}".format(
                        label, resolved))
        if len(report.problems) >= PROBLEM_LIMIT:
            _truncate_problems(report)
            break
    return report


def validate_database(path: Path) -> list[str]:
    """校验编译数据库，返回问题描述列表；空列表表示通过。

    Args:
        path (Path): compile_commands.json 路径。

    Returns:
        list[str]: 问题描述列表。
    """
    report = inspect_database(path)
    if not report.readable:
        return ["无法按 UTF-8 读取或解析为 JSON 数组：{0}".format(path)]
    return report.problems


def describe_db_problems(path: Path, problems: list[str]) -> str:
    """把校验问题拼成带可操作修复建议的错误信息。

    显式指定的数据库校验失败按配置错误（退出 2）处理；这里按问题类别给出
    修复方向，避免用户只看到 "file not found" 式的间接症状。

    Args:
        path (Path): 校验失败的数据库路径。
        problems (list[str]): :func:`validate_database` 的返回值。

    Returns:
        str: 多行错误信息（含逐条修复建议）。
    """
    lines = ["编译数据库校验失败：{0}".format(path)]
    lines.extend("- " + problem for problem in problems)
    lines.append("修复建议：")
    lines.append(
        "  - 条目 file 或 -I/-isystem 目录不存在：数据库多半来自另一次构建或"
        "另一台机器（源文件移动、构建目录变化后旧数据库即失效）；请重新生成，"
        "或删除 tidy.compile_commands 让 cxx-audit 自动生成（回退到内置 "
        "make -n 解析器）。")
    lines.append(
        "  - 路径/命令疑似 latin-1 乱码：工作区路径含非 ASCII 字符时，"
        "compiledb 等外部工具可能按非 UTF-8 解码（PYTHONUTF8=1 无法修复）；"
        "请删除 tidy.compile_commands 交给内置 UTF-8 解析器重新生成，或重新"
        "生成数据库。")
    lines.append(
        "  - 重新生成时遇到 qmake PCH 冲突：设置 "
        "project.configure_args = [\"-after\", \"CONFIG-=precompile_header\"]。")
    return "\n".join(lines)


# ---- make -n -B 日志解析 ----
#
# GNU make -n 下递归 make 会打印进入/离开子目录的提示，用来跟踪编译目录。
_MAKE_DIRECTORY_RE = re.compile(
    r"^make(?:\[\d+\])?: (Entering|Leaving) directory [`'](.*)['`]$")

# 编译器 token 的包装器；ccache 等后面跟的才是真正的编译命令。
_COMPILER_WRAPPERS = ("ccache", "distcc", "sccache", "icecc", "env")

# shell 控制符/重定向：编译命令之后的这些 token 不属于 clang 的 argv。
_TRUNCATE_TOKENS = frozenset(
    ("&&", "||", ";", "|", "&", ">", ">>", "<", "<<"))
_REDIRECT_PATTERN = re.compile(r"^\d*[<>]")

# 一条 recipe 行内的命令分隔符；``cd`` 的作用范围止于同一条分隔链。
_COMMAND_SEPARATORS = frozenset(("&&", "||", ";", "|", "&"))


def _logical_lines(text: str):
    """按 shell 语义合并反斜杠续行。

    make -n 可能把一条带反斜杠续行的编译命令按物理行打印，先合并，否则上下
    两半都识别不出完整的编译命令。

    Args:
        text (str): ``make -n -B`` 的输出文本。

    Yields:
        str: 合并后的逻辑行（未 strip）。
    """
    pending = ""
    for raw_line in text.splitlines():
        stripped = raw_line.rstrip()
        if stripped.endswith("\\"):
            pending += stripped[:-1].rstrip() + " "
            continue
        yield pending + stripped
        pending = ""
    if pending:
        yield pending.rstrip()


def _recipe_tokens(line: str) -> list[str] | None:
    """把一行 make recipe 拆成 token 列表。

    make 的 recipe 前缀（``@`` 静默、``-`` 忽略错误、``+`` 强制）不属于命令
    本身，这里先剥掉再分词；``$`` 变量未展开的 recipe 留给调用方按"无法
    解析"跳过。

    Args:
        line (str): ``make -n`` 输出的一行（已合并续行）。

    Returns:
        list[str] | None: token 列表；空行或拆分失败时为 None。
    """
    text = line.strip()
    if not text:
        return None
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    while text[:1] in ("@", "-", "+"):
        text = text[1:].lstrip()
    # 与 compile_commands 的 command 字段一样，按平台选择分词规则：
    # POSIX 用 shlex（反斜杠转义、引号分组），Windows 按 cmd 语义保留反斜杠，
    # 否则 ``C:\proj\a.cpp`` 会被 shlex 吃掉反斜杠。
    tokens = split_args(text)
    return tokens or None


def _split_segments(tokens: list[str]) -> list[list[str]]:
    """按 shell 控制符把一行 token 拆成命令段。

    Args:
        tokens (list[str]): 一行 recipe 的 token 列表。

    Returns:
        list[list[str]]: 命令段列表（可能含空段）。
    """
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _COMMAND_SEPARATORS:
            segments.append(current)
            current = []
        else:
            current.append(token)
    segments.append(current)
    return segments


def _cwd_target(tokens: list[str]) -> str | None:
    """取 ``cd`` 命令的目标目录（处理 Windows 的 ``/d`` 开关）。

    Args:
        tokens (list[str]): 一段命令的 token 列表，首项应为 ``cd``。

    Returns:
        str | None: 目标目录；不是 ``cd`` 或目标不可用时为 None。
    """
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token in ("/d", "/D"):
            index += 1
            continue
        if token.startswith("-"):
            return None
        return token
    return None


def _apply_cd(tokens: list[str], directory: str) -> str | None:
    """处理命令段里的 ``cd <dir>``，返回其后命令的工作目录。

    make -n 会把 ``cd /build/sub && g++ -c ...`` 原样打印；编译命令的实际
    cwd 是 cd 后的目录，按起始目录解析会得到错误的 file/directory。cd 的
    作用范围是一条 recipe 行（每个 &&/; 链），行结束即失效。

    Args:
        tokens (list[str]): 一段命令的 token 列表。
        directory (str): 该段之前的工作目录。

    Returns:
        str | None: 该段是 ``cd`` 时返回新的工作目录；否则 None。
    """
    if not tokens or tokens[0] != "cd":
        return None
    target = _cwd_target(tokens)
    if target is None:
        return None
    if is_absolute_path(target):
        return os.path.normpath(target)
    return os.path.normpath(os.path.join(directory, target))


def _iter_recipe_commands(text: str, start_directory):
    """按 make 语义逐条产出编译候选命令段。

    统一处理续行合并、``make[1]: Entering/Leaving directory`` 目录跟踪、
    recipe 前缀剥离、``cd`` 前缀与 shell 分隔符，两个工具的解析器共用这套
    迭代逻辑，只在"怎样从命令段生成条目"上不同。

    Args:
        text (str): ``make -n -B`` 的输出文本。
        start_directory (str | Path): make 的起始工作目录。

    Yields:
        tuple[list[str], str]: ``(命令段 token 列表, 该段的工作目录)``。
    """
    directories = [str(start_directory)]
    for line in _logical_lines(text):
        stripped = line.strip()
        if not stripped:
            continue
        match = _MAKE_DIRECTORY_RE.match(stripped)
        if match:
            if match.group(1) == "Entering":
                directories.append(match.group(2))
            elif len(directories) > 1:
                directories.pop()
            continue
        tokens = _recipe_tokens(stripped)
        if not tokens:
            continue
        line_directory = directories[-1]
        for segment in _split_segments(tokens):
            updated = _apply_cd(segment, line_directory)
            if updated is not None:
                line_directory = updated
                continue
            if segment:
                yield segment, line_directory


def _compiler_name(token: str) -> str:
    """取编译器 token 的可比较文件名部分。

    Args:
        token (str): 命令里的一个 token。

    Returns:
        str: 小写文件名（去掉 .exe 与版本后缀）。
    """
    name = token.strip().strip('"').strip("'").replace("\\", "/")
    name = name.rsplit("/", 1)[-1].lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return re.sub(r"-[\d.]+$", "", name)


def _is_compiler(token: str) -> bool:
    """判断 token 是否像 C/C++ 编译器。

    Args:
        token (str): 命令里的一个 token。

    Returns:
        bool: 像编译器时返回 True。
    """
    name = _compiler_name(token)
    return (name in ("clang-cl",)
            or name.endswith(("g++", "gcc", "clang++", "clang", "c++",
                              "cxx", "cc")))


def _command_start(tokens: list[str]) -> int | None:
    """返回真正编译命令在 token 列表里的起始下标。

    Args:
        tokens (list[str]): recipe 的 token 列表。

    Returns:
        int | None: 编译命令起始下标；找不到编译器时返回 None。
    """
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-"):
            return None
        base = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base in _COMPILER_WRAPPERS or (
                base.endswith(".exe") and base[:-4] in _COMPILER_WRAPPERS):
            index += 1
            if base.startswith("env") or base == "env":
                while index < len(tokens) and "=" in tokens[index]:
                    index += 1
            continue
        break
    if index >= len(tokens) or not _is_compiler(tokens[index]):
        return None
    return index


def _compile_command_tokens(tokens: list[str]) -> list[str] | None:
    """从 recipe token 列表里截出纯编译命令。

    Args:
        tokens (list[str]): recipe 的全部 token。

    Returns:
        list[str] | None: 从编译器开始的纯编译命令；找不到编译器时为 None。
    """
    start = _command_start(tokens)
    if start is None:
        return None
    command = tokens[start:]
    for index, token in enumerate(command):
        if token in _TRUNCATE_TOKENS or _REDIRECT_PATTERN.match(token):
            return command[:index]
    return command


def _resolve_source(token: str, cwd: Path, root: Path | None) -> Path | None:
    """把 recipe 里的源文件 token 解析成真实存在的文件。

    Args:
        token (str): 源文件 token（可能带引号）。
        cwd (Path): recipe 的工作目录。
        root (Path | None): 项目根目录，作为相对路径的第二候选。

    Returns:
        Path | None: 存在且是翻译单元的文件；否则 None。
    """
    path = Path(token.strip().strip('"').strip("'"))
    candidates = [path] if path.is_absolute() else [cwd / path]
    if not path.is_absolute() and root is not None:
        candidates.append(root / path)
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if (resolved.is_file()
                and resolved.suffix.lower() in TRANSLATION_UNIT_SUFFIXES):
            return resolved
    return None


def parse_make_dry_run(text: str, build_dir: Path,
                       root: Path | None = None) -> list[dict]:
    """按 UTF-8 文本解析 ``make -n -B`` 输出，生成编译数据库条目。

    compiledb 的缺陷在非 UTF-8 解码，无法通过环境变量绕过；这里自己解析
    make 干跑日志（文本已由 :func:`cxx_tools.common.process.run_command` 按
    UTF-8 解码）。只保留"编译器命令 + 真实存在的 C/C++ 源文件"的条目：
    qmake/cmake 的 moc/uic 等生成步骤、以及干跑阶段还不存在的生成源文件都会
    被排除。

    Args:
        text (str): ``make -n -B`` 的输出文本。
        build_dir (Path): make 的工作目录。
        root (Path | None): 项目根目录；相对源文件路径的第二候选。

    Returns:
        list[dict]: compile_commands.json 条目列表（可能为空）。
    """
    entries: dict[tuple[str, str], dict] = {}
    for tokens, directory in _iter_recipe_commands(text, build_dir):
        command = _compile_command_tokens(tokens)
        if not command:
            continue
        cwd = Path(directory)
        sources = [(token, _resolve_source(token, cwd, root))
                   for token in command
                   if not token.startswith("-")]
        source = next(((token, path) for token, path in reversed(sources)
                       if path is not None), None)
        if source is None:
            continue
        file_path = source[1]
        output = None
        for index, token in enumerate(command):
            if token == "-o" and index + 1 < len(command):
                output = command[index + 1]
        entry = {
            "directory": str(cwd),
            "file": str(file_path),
            "arguments": list(command),
        }
        if output:
            entry["output"] = output
        entries.setdefault((entry["directory"], entry["file"]), entry)
    return list(entries.values())


def _looks_like_source_file(token: str) -> bool:
    """判断 token 是否像 C/C++ 源文件参数。

    Args:
        token (str): 一个命令参数。

    Returns:
        bool: 以已知源文件后缀结尾且不是选项时返回 True。
    """
    if not token or token.startswith("-"):
        return False
    return token.lower().endswith(tuple(SOURCE_SUFFIXES))


def parse_make_compile_commands(text: str, directory) -> list[dict]:
    """解析 ``make -n -B`` 输出里的编译命令（宽松口径）。

    只认包含 ``-c`` 且带 C/C++ 源文件参数的命令段，忽略链接命令、echo 和
    make 提示行；用 ``make[1]: Entering directory '...'`` 跟踪子目录，使
    递归 Makefile（qmake 子工程、CMake Unix Makefiles）的编译目录正确。
    与 :func:`parse_make_dry_run` 不同，这里保留命令行里原始的源文件写法
    （不要求文件在干跑阶段已存在），供之后按构建目录约定回填。

    Args:
        text (str): ``make -n -B`` 的 stdout。
        directory (str | Path): make 的起始工作目录。

    Returns:
        list[dict]: 编译数据库记录（按首次出现顺序去重）。
    """
    entries: list[dict] = []
    seen = set()
    for tokens, current in _iter_recipe_commands(text, directory):
        if "-c" not in tokens:
            continue
        sources = [token for token in tokens if _looks_like_source_file(token)]
        if not sources:
            continue
        entry = {
            "directory": current,
            "file": sources[-1],
            "arguments": list(tokens),
        }
        key = (entry["directory"], entry["file"], tuple(entry["arguments"]))
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
    return entries


# ---- 生成 ----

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
        ok (bool): 命令成功、解析出条目且写盘成功。
        entries (list[dict]): 解析出的条目。
        database (Path | None): 写出的数据库路径。
        result (CommandResult | None): make 的运行结果，供调用方打印输出。
        error (str): 失败类别：``command``/``empty``/``write``；成功为空串。
        detail (str): 写盘失败时的错误文本。
    """

    ok: bool
    entries: list = field(default_factory=list)
    database: Path | None = None
    result: CommandResult | None = None
    error: str = ""
    detail: str = ""


def generate_native_database(make: str, build_dir, run, root=None,
                             mode: str = "strict") -> NativeDatabase:
    """执行 ``make -n -B``，按 UTF-8 解析输出并写出 compile_commands.json。

    不经过 compiledb：它按非 UTF-8 解码 make 输出，工作区路径含中文时会生成
    mojibake 数据库。调用方注入 ``run``（一般是工具的 run_command/run_tool
    包装），本函数只负责执行、解析与写盘，不打印任何提示。

    Args:
        make (str): make 可执行文件路径或命令名。
        build_dir (str | Path): make 的工作目录，也是数据库输出目录。
        run (callable): ``run(command, cwd=...) -> CommandResult``。
        root (Path | None): 项目根目录；严格口径解析相对源文件时使用。
        mode (str): ``strict`` 用 :func:`parse_make_dry_run`（要求源文件已
            存在、输出绝对路径）；``loose`` 用
            :func:`parse_make_compile_commands`（保留命令行原始写法）。

    Returns:
        NativeDatabase: 生成结果；失败时 ``error`` 说明原因。
    """
    result = run([make, "-n", "-B"], cwd=build_dir)
    if result.returncode != 0:
        return NativeDatabase(False, result=result, error="command")
    if mode == "loose":
        entries = parse_make_compile_commands(result.stdout, build_dir)
    else:
        entries = parse_make_dry_run(result.output, build_dir, root)
    if not entries:
        return NativeDatabase(False, result=result, error="empty")
    path = database_path(build_dir)
    try:
        write_database(path, entries)
    except OSError as exc:
        return NativeDatabase(False, entries=entries, result=result,
                              error="write", detail=str(exc))
    return NativeDatabase(True, entries=entries, database=path, result=result)


# ---- clang-tidy 数据库清洗 ----
#
# clang-tidy 基于 clang，不认 GCC 的私有参数与 qmake ``precompile_header``
# 生成的 ``-include <TARGET>``（gcc ``.gch``）。这类内容会让整份编译命令以
# clang-diagnostic-error 失败，与静态分析无关，可以剔除。所列参数来自
# MinGW GCC（win32-g++）和部分 GCC 专有开关，POSIX/Windows 都可能出现，
# 清洗必须在两个平台都生效。
_GCC_ONLY_ARGUMENTS = ("-fno-keep-inline-dllexport", "-mthreads")
_GCC_ONLY_PREFIXES = ("-Wa,",)

# qmake 的 gcc PCH 产物后缀；clang 不能直接 -include 它们。
_PCH_OUTPUT_SUFFIXES = (".gch", ".pch")

# 缺失文件的基名里出现这些预编译头常见标记时按 PCH 引用剔除。
_PCH_NAME_HINTS = ("pch", "precompiled", "precomp", "stdafx")


def is_gcc_only(argument) -> bool:
    """判断参数是否只对 GCC 有意义。

    Args:
        argument (object): 编译命令里的一个参数。

    Returns:
        bool: 需要从 clang-tidy 数据库里剔除时返回 True。
    """
    if not isinstance(argument, str):
        return False
    if argument in _GCC_ONLY_ARGUMENTS:
        return True
    return any(argument.startswith(prefix) for prefix in _GCC_ONLY_PREFIXES)


def is_pch_include(value: str, target: str = "",
                   directory: Path | None = None) -> bool:
    """保守判断 ``-include`` 的值是不是 qmake 生成的 PCH 引用。

    qmake 的 ``precompile_header`` 会给每条编译命令追加预编译头引用，clang
    不认 gcc 的 ``.gch`` 机制，会以 ``file not found [clang-diagnostic-error]``
    让整个 tidy 阶段失败。实测两种形态：

    * POSIX qmake：``-include <TARGET>``，构建目录下有 ``<TARGET>.gch``
      （目录或文件）；
    * Windows win32-g++：``-include release/pch.h``，同级有
      ``release/pch.h.gch``。

    判定必须保守，避免误删项目真实的 ``-include``：

    1. 值本身以 ``.gch``/``.pch`` 结尾（clang 不能直接 include PCH 产物）；
    2. 同级存在 ``<值>.gch``/``<值>.pch``（覆盖 win32-g++ 的
       ``release/pch.h`` 形态，即使 pch.h 源文件真实存在也按 PCH 处理）；
    3. 值的基名与 ``target`` 相同（qmake 裸 TARGET 形态；构建目录里同名的
       可执行文件不影响判定，因此先于"真实存在即保留"判断）；
    4. 值真实存在且没有 PCH 产物 → 保留（真实头文件）；
    5. 值不存在时，基名含 pch/预编译头常见名、或基名无扩展名且形如 TARGET
       （未配置 target 时放宽为任意无扩展名裸名）才剔除；缺失但看起来正常
       的头文件（``extra.h``）保留。

    Args:
        value (str): ``-include`` 后面的值。
        target (str): 工程目标名（qmake TARGET）；空串表示未配置。
        directory (Path | None): 编译命令的工作目录；None 表示当前目录。

    Returns:
        bool: 该 ``-include`` 是 PCH 引用、应从数据库剔除时返回 True。
    """
    text = str(value).strip().strip('"').strip("'")
    if not text or text.startswith("-"):
        return False
    base = Path(directory) if directory is not None else Path.cwd()
    referenced = Path(text)
    if not referenced.is_absolute():
        referenced = base / referenced
    # 1) 值本身是 PCH 产物。
    if str(referenced).lower().endswith(_PCH_OUTPUT_SUFFIXES):
        return True
    # 2) 同级 <值>.gch/.pch 存在：win32-g++ 的 ``-include release/pch.h``
    #    形态（pch.h 是真实源文件，PCH 产物是 pch.h.gch）。
    for suffix in _PCH_OUTPUT_SUFFIXES:
        if Path(str(referenced) + suffix).exists():
            return True
    name = referenced.name
    # 3) qmake 裸 TARGET 形态。构建目录里的可执行文件可能与 TARGET 同名，
    #    所以必须放在"真实存在即保留"之前。
    if target and name.casefold() == target.casefold():
        return True
    # 4) 真实存在的头文件/文件保留。
    if referenced.exists():
        return False
    # 5) 缺失的值：只有 PCH 常见形态才剔除，正常缺失头文件保留。
    lowered = name.lower()
    if any(hint in lowered for hint in _PCH_NAME_HINTS):
        return True
    if "." not in name:
        return not target or name.casefold() == target.casefold()
    return False


def clean_arguments(arguments, target: str = "",
                    directory: Path | None = None) -> list:
    """剔除 clang-tidy 无法消费的 GCC 参数与 qmake PCH 引用。

    Args:
        arguments (list): 编译命令参数列表；非字符串元素原样保留。
        target (str): 工程目标名（qmake TARGET）。
        directory (Path | None): 编译命令工作目录（相对路径按它解析）。

    Returns:
        list: 清洗后的参数列表；没有变化时内容与输入一致。
    """
    cleaned: list = []
    index = 0
    total = len(arguments)
    while index < total:
        argument = arguments[index]
        if not isinstance(argument, str):
            cleaned.append(argument)
            index += 1
            continue
        if (argument == "-include" and index + 1 < total
                and is_pch_include(arguments[index + 1], target, directory)):
            # 连同后面的值一起丢掉，避免把已剔除的 -include 留在命令里。
            index += 2
            continue
        if not is_gcc_only(argument):
            cleaned.append(argument)
        index += 1
    return cleaned


def clean_command(command: str, target: str = "",
                  directory: Path | None = None) -> str:
    """从单个命令行字符串里剔除 GCC 专有参数和 qmake PCH 引用。

    只在数据库是 ``command`` 字符串形态时使用；按平台命令行规则分词后清洗，
    再用空格拼回（路径含空格时参数边界会丢失，调用方通常应改写为
    ``arguments`` 列表）。

    Args:
        command (str): 完整的编译命令字符串。
        target (str): 工程目标名（qmake TARGET）。
        directory (Path | None): 编译命令工作目录。

    Returns:
        str: 过滤后的命令字符串。
    """
    cleaned = clean_arguments(split_args(command), target, directory)
    return " ".join(item for item in cleaned if isinstance(item, str))


def clean_database_entries(entries: list, database, target: str = "",
                           command_style: str = "arguments"):
    """清洗数据库条目里的 GCC 私有参数与 qmake PCH 引用。

    Args:
        entries (list): compile_commands 条目列表。
        database (str | Path): 数据库路径；条目缺 ``directory`` 时按它所在目录。
        target (str): 工程目标名（qmake TARGET）。
        command_style (str): ``command`` 形态条目清洗后写成 ``arguments``
            列表（``arguments``，audit 用）还是拼回 ``command`` 字符串
            （``string``，standardize 沿用旧行为）。

    Returns:
        tuple[list, bool, list[str]]: 清洗后的条目、是否有变化、每个条目编译
        命令的首个 token（供调用方检测 MinGW/GCC 工具链）。
    """
    prepared: list = []
    changed = False
    compilers: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            prepared.append(entry)
            continue
        copied = dict(entry)
        arguments = entry_arguments(copied)
        if arguments:
            compilers.append(arguments[0])
        directory = entry_directory(copied, database)
        raw_arguments = copied.get("arguments")
        if isinstance(raw_arguments, list):
            cleaned = clean_arguments(raw_arguments, target, directory)
            if cleaned != raw_arguments:
                copied["arguments"] = cleaned
                changed = True
        elif isinstance(copied.get("command"), str):
            original = split_args(copied["command"])
            cleaned = clean_arguments(original, target, directory)
            if cleaned != original:
                changed = True
                if command_style == "string":
                    copied["command"] = " ".join(
                        item for item in cleaned if isinstance(item, str))
                else:
                    # command 字符串里的引号无法可靠重建（路径含空格时
                    # " ".join 会把参数拆坏）；统一改写为 arguments 列表，
                    # clang-tidy 同样接受，且参数边界不会丢失。
                    copied.pop("command", None)
                    copied["arguments"] = cleaned
        prepared.append(copied)
    return prepared, changed, compilers


def database_compiler(compile_dir) -> str:
    """返回编译数据库第一条命令的编译器基名（小写，去掉 .exe）。

    Args:
        compile_dir (str | Path): compile_commands.json 所在目录。

    Returns:
        str: 编译器基名；数据库缺失、损坏或格式不认识时返回空串。
    """
    if compile_dir is None:
        return ""
    entries = load_database(compile_dir)
    if not entries:
        return ""
    entry = entries[0]
    if not isinstance(entry, dict):
        return ""
    arguments = entry.get("arguments")
    if isinstance(arguments, list) and arguments:
        compiler = arguments[0]
    elif isinstance(entry.get("command"), str):
        # 编译器可能带引号（路径含空格，如 "C:/Program Files/.../cl.exe"）：
        # 按平台命令行规则分词，否则引号会让 cl 被误判成未知编译器而错误
        # 追加 GNU target。
        parts = split_args(entry["command"])
        compiler = parts[0] if parts else ""
    else:
        compiler = ""
    if not isinstance(compiler, str):
        return ""
    base = os.path.basename(compiler.replace("\\", "/")).lower()
    if base.endswith(".exe"):
        base = base[:-len(".exe")]
    return base


def is_mingw_compiler(compiler: str) -> bool:
    """判断编译命令的编译器是否属于 MinGW/GCC 家族。

    Args:
        compiler (str): 编译命令首项（可能带路径/引号）。

    Returns:
        bool: MinGW/GCC 编译器返回 True。
    """
    name = os.path.basename(str(compiler).strip().strip('"')
                           .replace("\\", "/")).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return ("mingw" in name
            or name.startswith(("g++", "gcc", "c++", "cc"))
            or name.endswith(("-g++", "-gcc", "-gcc-")))


def mingw_target(compiler: str) -> str:
    """返回 clang 在 Windows 上应使用的 MinGW target triple。

    Args:
        compiler (str): 编译命令首项。

    Returns:
        str: ``x86_64-w64-windows-gnu`` 或 ``i686-w64-windows-gnu``。
    """
    lowered = str(compiler).replace("\\", "/").lower()
    if "i686" in lowered or "i386" in lowered:
        return "i686-w64-windows-gnu"
    return "x86_64-w64-windows-gnu"


def mingw_toolchain_root(compiler: str) -> str | None:
    """从编译器路径推导 MinGW 根目录（``.../ucrt64/bin/g++.exe`` → ``.../ucrt64``）。

    推不出（裸命令名、非绝对路径、根目录不存在）时返回 None，调用方只加
    ``--target``。不硬编码 MSYS2 路径。

    Args:
        compiler (str): 编译命令首项。

    Returns:
        str | None: MinGW 根目录（正斜杠形式）；推不出时为 None。
    """
    text = str(compiler).strip().strip('"').replace("\\", "/")
    is_absolute = (text.startswith("/")
                   or (len(text) > 2 and text[1] == ":" and text[2] == "/"))
    if not is_absolute or "/" not in text:
        return None
    directory = text.rsplit("/", 1)[0]
    if not directory.lower().endswith("/bin"):
        return None
    root = directory[: -len("/bin")]
    if root and (Path(root) / "include").is_dir():
        return root
    return None


def mingw_tidy_arguments(compiler: str, extra_args) -> list[str]:
    """返回 Windows 上为 MinGW/GCC 数据库追加给 clang-tidy 的参数。

    用户 ``extra_args`` 里已显式给出的 ``--target``/``--gcc-toolchain`` 不
    重复追加。

    Args:
        compiler (str): 数据库里检测到的 MinGW/GCC 编译器（命令首项）。
        extra_args (list[str] | None): 用户配置的额外 clang-tidy 参数。

    Returns:
        list[str]: 要追加的参数。
    """
    extra: list[str] = []
    user_text = " ".join(extra_args or [])
    if "--target" not in user_text:
        extra.append("--extra-arg=--target=" + mingw_target(compiler))
    toolchain = mingw_toolchain_root(compiler)
    if toolchain and "--gcc-toolchain" not in user_text:
        extra.append("--extra-arg=--gcc-toolchain=" + toolchain)
    return extra


def tidy_target_arguments(compile_dir, extra_args) -> list[str]:
    """返回 Windows 上要追加给 clang-tidy 的目标参数列表。

    pip 版 clang-tidy 默认按 MSVC 目标解析标准库；工程的编译数据库来自
    MinGW 的 g++ 时，两者混用会把 MSVC 头文件当标准库。这里在 Windows 上
    补 ``--extra-arg=--target=x86_64-w64-windows-gnu``：

    - 数据库里的编译器是 GNU 系（g++/gcc/clang 等）→ 追加；
    - 推断不出编译器（数据库缺失/损坏）→ 也追加，让 GNU 目标成为缺省；
    - 编译器是 MSVC（cl）→ 不追加；
    - 用户 ``tidy_extra_args`` 里已经写了 ``--target`` → 不重复追加。

    POSIX 上恒返回空列表。

    Args:
        compile_dir (str | Path | None): compile_commands.json 所在目录。
        extra_args (list[str] | None): 用户配置的额外 clang-tidy 参数。

    Returns:
        list[str]: 要追加的参数。
    """
    if not host.is_windows() or compile_dir is None:
        return []
    configured = " ".join(extra_args or [])
    if "--target" in configured:
        return []
    if database_compiler(compile_dir) == "cl":
        return []
    return [TIDY_TARGET_ARGUMENT]


# ---- 新鲜度判断 ----

@dataclass(frozen=True)
class StaleInfo:
    """编译数据库与项目文件的 mtime 比对结果。

    Attributes:
        stale (bool): 数据库早于最新的项目输入文件。
        db_mtime (float | None): 数据库修改时间；文件不存在时为 None。
        newest_path (Path | None): 最新的项目输入文件。
        newest_mtime (float | None): 最新项目输入文件的修改时间。
    """

    stale: bool = False
    db_mtime: float | None = None
    newest_path: Path | None = None
    newest_mtime: float | None = None


def check_staleness(db_path: Path, input_files) -> StaleInfo:
    """比对编译数据库与项目输入文件的修改时间。

    严格"比数据库新"才算陈旧（相等不算），避免文件系统时间精度或生成顺序
    造成每次都误报。

    Args:
        db_path (Path): compile_commands.json 路径。
        input_files (Iterable[str | Path]): 参与比对的工程文件/源码。

    Returns:
        StaleInfo: 新鲜度比对结果；数据库不存在时 ``stale=False``。
    """
    try:
        db_mtime = Path(db_path).stat().st_mtime
    except OSError:
        return StaleInfo()
    newest_path: Path | None = None
    newest_mtime: float | None = None
    for path in input_files:
        path = Path(path)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if newest_mtime is None or mtime > newest_mtime:
            newest_path, newest_mtime = path, mtime
    if newest_mtime is None:
        return StaleInfo(False, db_mtime)
    return StaleInfo(db_mtime < newest_mtime, db_mtime,
                     newest_path, newest_mtime)


def find_stale_input(db_path: Path, input_files):
    """返回比编译数据库更新的最新输入文件。

    Args:
        db_path (Path): compile_commands.json 路径。
        input_files (Iterable[str | Path]): 参与比对的工程文件/源码；数据库
            自身即使出现在列表里也会被跳过。

    Returns:
        Path | None: 比数据库新的最新一个输入文件；数据库不存在或不陈旧时
        为 None。
    """
    database = Path(db_path)
    try:
        newest_mtime = database.stat().st_mtime
    except OSError:
        return None
    database_absolute = os.path.abspath(str(database))
    stale = None
    for path in input_files:
        path = Path(path)
        if os.path.abspath(str(path)) == database_absolute:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime > newest_mtime:
            stale = path
            newest_mtime = mtime
    return stale


def format_staleness(info: StaleInfo, db_path: Path) -> str:
    """生成人类可读的"数据库过期"说明。

    Args:
        info (StaleInfo): :func:`check_staleness` 的结果。
        db_path (Path): 编译数据库路径。

    Returns:
        str: 一行说明，含数据库与最新项目文件的时间。
    """

    def _format(value: float | None) -> str:
        """把时间戳格式化成可读文本。"""
        if value is None:
            return "（未知）"
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")

    return ("编译数据库可能过期：{0}（{1}）早于项目文件 {2}（{3}）".format(
        db_path, _format(info.db_mtime), info.newest_path,
        _format(info.newest_mtime)))
