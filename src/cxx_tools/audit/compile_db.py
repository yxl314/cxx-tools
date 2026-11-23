# -*- coding: utf-8 -*-
"""编译数据库的校验、原生生成与过期判定。

外部工具（compiledb 等）生成的 compile_commands.json 可能包含编码损坏的
路径，或指向不存在的文件/头文件目录。clang-tidy 拿到坏数据库时只会对每个文件
重复报 "file not found"，排障方向容易被误导成"clang 版本不兼容"。因此使用
数据库之前先做健全性校验；校验失败时由 :func:`parse_make_dry_run` 直接按
UTF-8 解析 ``make -n -B`` 日志重新生成，不再经过外部工具的非 UTF-8 解码。

:func:`check_staleness` 另外比对数据库与项目文件（构建入口、源码清单）的
mtime：早于工程文件的数据库可能缺少新增源文件的编译命令，tidy 会把它当成
"不在编译库"跳过，看起来像"该文件没问题"，实际根本没检查。

本模块只做纯数据读写与解析，不执行命令：``make`` 由调用方（build.Builder）
运行后把输出文本传进来，测试因此不需要真实构建。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import re
import shlex
from pathlib import Path

from .config.model import Config
from .sources import TRANSLATION_UNIT_SUFFIXES, iter_sources
from ..common import host

# 单条数据库最多报多少个问题：坏数据库往往每条都坏，全部列出来会淹没终端。
PROBLEM_LIMIT = 5

# UTF-8 多字节序列被按 latin-1 解码后会落在这些区间，形成
# "æ¡\x8cé\x9d¢" 一类乱码。单个带重音字符（Café）是合法的，因此：
#   * 出现 C1 控制字符（0x80-0x9F）直接判定损坏；
#   * 0xA0-0xBF 连续两个及以上（UTF-8 续字节被解码的典型特征）判定损坏；
#   * 0xC2/0xC3 后紧跟高位字节（UTF-8 双字节字符被解码）判定损坏。
_MOJIBAKE_CONTINUATION_MIN = 2

# 编译器 token 的包装器；ccache 等后面跟的才是真正的编译命令。
_COMPILER_WRAPPERS = ("ccache", "distcc", "sccache", "icecc", "env")

# recipe 里的工作目录前缀，例如 ``cd /path/build && g++ ...``。Windows 的
# cmd 写法可能带 ``/d``（切盘符）开关，属于前缀而不是目录名。
_CD_PREFIX = re.compile(
    r"^\(?\s*cd\s+(?:/d\s+)?(.+?)\s*(?:&&|;)\s*(.+?)\)?$")


def _split_windows_command(command: str) -> list[str]:
    """按 Windows 命令行规则拆分 ``command`` 字符串。

    Windows 路径里的反斜杠是普通字符，不能用 POSIX 规则（反斜杠转义）拆分；
    双引号内允许空格。典型形态：``cl /I C:\\Program Files\\Qt\\include a.cpp``
    或 ``g++ -I"C:\\Program Files\\Qt\\include" a.cpp``。

    Args:
        command (str): 完整命令行。

    Returns:
        list[str]: 参数列表。
    """
    tokens: list[str] = []
    current: list[str] = []
    quoted = False
    for char in command:
        if char == '"':
            quoted = not quoted
        elif char.isspace() and not quoted:
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(char)
    if current:
        tokens.append("".join(current))
    return tokens


def split_command(command: str) -> list[str]:
    """把编译数据库条目的 ``command`` 字符串拆成参数列表。

    ``arguments`` 是首选字段；只有旧式数据库才只给 ``command``。``command``
    里可能带引号包裹的、含空格的头文件路径（Windows 上尤其常见），直接
    ``str.split()`` 会把它们拆坏，导致校验误报目录不存在、PCH 清洗改坏命令。

    Args:
        command (str): 命令行字符串。

    Returns:
        list[str]: 参数列表。
    """
    if host.is_windows():
        return _split_windows_command(command)
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def entry_arguments(entry: dict) -> list[str] | None:
    """返回编译数据库条目的参数列表。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Returns:
        list[str] | None: 参数列表；无法解析时返回 None。
    """
    arguments = entry.get("arguments")
    if isinstance(arguments, list) and arguments:
        return [str(item) for item in arguments]
    command = entry.get("command")
    if isinstance(command, str) and command.strip():
        return split_command(command)
    return None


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
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        entries = json.loads(text)
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    return entries


def looks_like_mojibake(text: str) -> bool:
    """判断文本是否带有 latin-1 乱码特征。

    只看字符分布，不猜原文编码：错按 latin-1 解码的 UTF-8 多字节序列会留下
    C1 控制字符与连续的 0xA0-0xBF 续字节字符，正常路径几乎不会出现。

    Args:
        text (str): 待检查文本（命令、文件、目录等拼接后的字符串）。

    Returns:
        bool: 疑似乱码时返回 True。
    """
    continuation = 0
    previous = 0
    for char in text:
        code = ord(char)
        if 0x80 <= code <= 0x9F:
            return True
        if 0xA0 <= code <= 0xBF:
            continuation += 1
            if continuation >= _MOJIBAKE_CONTINUATION_MIN:
                return True
        else:
            continuation = 0
        if previous in (0xC2, 0xC3) and code >= 0x80:
            return True
        previous = code
    return False


def _entry_text(entry: dict) -> str:
    """把条目的路径与命令拼成一段文本，供乱码特征检查。

    Args:
        entry (dict): compile_commands.json 的单条记录。

    Returns:
        str: 条目文本。
    """
    parts = [str(entry.get("file", "")), str(entry.get("directory", "")),
             str(entry.get("output", ""))]
    arguments = entry_arguments(entry)
    if arguments:
        parts.extend(arguments)
    return " ".join(parts)


def entry_include_dirs(arguments: list[str]) -> list[str]:
    """从编译参数里提取 ``-I``/``-isystem`` 等头文件目录。

    Args:
        arguments (list[str]): 编译命令参数列表。

    Returns:
        list[str]: 头文件目录原始值（可能是相对路径）。
    """
    directories: list[str] = []
    separators = ("-I", "-isystem", "-iquote", "-idirafter")
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument in separators and index + 1 < len(arguments):
            directories.append(arguments[index + 1])
            index += 2
            continue
        for prefix in separators:
            if argument.startswith(prefix) and len(argument) > len(prefix):
                directories.append(argument[len(prefix):])
                break
        index += 1
    return directories


def _resolve(base: Path, value: str) -> Path:
    """解析数据库里的相对路径。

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


def validate_compile_db(path: Path) -> list[str]:
    """校验编译数据库的条目是否可用。

    检查三项：条目 ``file`` 存在、``-I``/``-isystem`` 目录存在、路径/命令中
    带 latin-1 乱码特征。空数据库不算损坏（tidy 会在"没有可审计 TU"时给出
    更明确的错误），这里只报结构性/编码性问题。

    Args:
        path (Path): compile_commands.json 路径。

    Returns:
        list[str]: 问题描述列表；空列表表示校验通过。
    """
    entries = load_entries(path)
    if entries is None:
        return ["无法按 UTF-8 读取或解析为 JSON 数组：{0}".format(path)]
    problems: list[str] = []
    for index, entry in enumerate(entries):
        label = "第 {0} 条".format(index + 1)
        if not isinstance(entry, dict):
            problems.append("{0}不是 JSON 对象".format(label))
            continue
        directory = entry.get("directory")
        base = (Path(directory) if isinstance(directory, str) and directory.strip()
                else path.parent)
        raw_file = entry.get("file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            problems.append("{0}缺少 file 字段".format(label))
        elif not _resolve(base, raw_file).is_file():
            problems.append("{0}的 file 不存在：{1}".format(
                label, _resolve(base, raw_file)))
        if looks_like_mojibake(_entry_text(entry)):
            problems.append(
                "{0}的路径/命令疑似编码损坏（latin-1 乱码特征）".format(label))
        arguments = entry_arguments(entry)
        if arguments is None:
            # compile_commands 规范要求每条记录至少有一个非空的 command 或
            # arguments；两者都缺时 clang-tidy 对每个文件报难以定位的错误，
            # 这里按数据库结构问题提前拦下（显式 DB → 配置错误退出 2）。
            problems.append(
                "{0}缺少 command 或非空 arguments".format(label))
        else:
            for include in entry_include_dirs(arguments):
                if not _resolve(base, include).is_dir():
                    problems.append("{0} 的 -I/-isystem 目录不存在：{1}".format(
                        label, _resolve(base, include)))
        if len(problems) >= PROBLEM_LIMIT:
            problems = problems[:PROBLEM_LIMIT]
            problems.append("（问题过多，仅列前 {0} 条）".format(PROBLEM_LIMIT))
            break
    return problems


def describe_db_problems(path: Path, problems: list[str]) -> str:
    """把校验问题拼成带可操作修复建议的错误信息。

    显式指定的数据库校验失败按配置错误（退出 2）处理；这里按问题类别给出
    修复方向，避免用户只看到"file not found"式的间接症状。

    Args:
        path (Path): 校验失败的数据库路径。
        problems (list[str]): :func:`validate_compile_db` 的返回值。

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


def write_compile_db(path: Path, entries: list) -> None:
    """以 UTF-8 写出编译数据库。

    Args:
        path (Path): 目标路径。
        entries (list): JSON 数组内容。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")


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
    tokens = split_command(text)
    return tokens or None


# shell 控制符/重定向：编译命令之后的这些 token 不属于 clang 的 argv。
_TRUNCATE_TOKENS = frozenset(("&&", "||", ";", "|", "&", ">", ">>", "<", "<<"))
_REDIRECT_PATTERN = re.compile(r"^\d*[<>]")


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
    make 干跑日志（文本已由 :func:`cxx_tools.common.process.run_command` 按 UTF-8
    解码）。只保留"编译器命令 + 真实存在的 C/C++ 源文件"的条目：qmake/cmake
    的 moc/uic 等生成步骤、以及干跑阶段还不存在的生成源文件都会被排除。

    Args:
        text (str): ``make -n -B`` 的输出文本。
        build_dir (Path): make 的工作目录。
        root (Path | None): 项目根目录；相对源文件路径的第二候选。

    Returns:
        list[dict]: compile_commands.json 条目列表（可能为空）。
    """
    joined = text.replace("\\\r\n", " ").replace("\\\n", " ")
    entries: dict[tuple[str, str], dict] = {}
    for line in joined.splitlines():
        match = _CD_PREFIX.match(line.strip())
        cwd = build_dir
        recipe = line
        if match:
            directory_text = match.group(1).strip().strip('"').strip("'")
            candidate = Path(directory_text)
            cwd = candidate if candidate.is_absolute() else build_dir / candidate
            try:
                cwd = cwd.resolve()
            except OSError:
                pass
            recipe = match.group(2)
        tokens = _recipe_tokens(recipe)
        if not tokens:
            continue
        command = _compile_command_tokens(tokens)
        if not command:
            continue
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


def _absolute(root: Path, path: Path) -> Path:
    """把配置里的路径按项目根解析成绝对路径。

    Args:
        root (Path): 项目根目录。
        path (Path): 配置路径（可能是相对路径）。

    Returns:
        Path: 绝对路径（不解析符号链接）。
    """
    return path if path.is_absolute() else (root / path)


def _project_script_patterns(build_system: str) -> tuple[str, ...]:
    """返回构建入口/工程脚本的文件名模式。

    Args:
        build_system (str): ``cmake`` 或 ``qmake``。

    Returns:
        tuple[str, ...]: 需要参与新鲜度比对的 glob 模式。
    """
    if build_system == "qmake":
        return ("*.pro", "*.pri", "*.prf")
    return ("CMakeLists.txt", "*.cmake")


def _skipped_dirs(cfg: Config) -> tuple[Path, ...]:
    """返回不参与新鲜度扫描的目录（排除项与各构建目录）。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        tuple[Path, ...]: 绝对目录路径。
    """
    root = cfg.project.root
    dirs = [_absolute(root, Path(item)) for item in cfg.project.excludes]
    dirs.extend(_absolute(root, path) for path in (
        cfg.project.build_dir, cfg.asan.build_dir, cfg.ubsan.build_dir,
        cfg.valgrind.build_dir))
    return tuple(dirs)


def _is_under_skipped(path: Path, skipped: tuple[Path, ...]) -> bool:
    """判断路径是否落在被跳过的目录下。

    Args:
        path (Path): 待判断路径。
        skipped (tuple[Path, ...]): 被跳过的目录。

    Returns:
        bool: 落在任一被跳过目录下时返回 True。
    """
    for directory in skipped:
        if path == directory or directory in path.parents:
            return True
    return False


def project_input_files(cfg: Config) -> list[Path]:
    """收集判断编译数据库新鲜度要对比的项目文件。

    包含构建入口（``project.project_file``）、构建系统脚本（qmake 的
    ``*.pro``/``*.pri``/``*.prf``，CMake 的 ``CMakeLists.txt``/``*.cmake``）
    与源码清单。构建目录和 ``project.excludes`` 下的文件不参与比对。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        list[Path]: 去重后的项目输入文件。
    """
    root = cfg.project.root
    skipped = _skipped_dirs(cfg)
    candidates: list[Path] = []
    project_file = root / cfg.project.project_file
    if project_file.is_file():
        candidates.append(project_file)
    for pattern in _project_script_patterns(cfg.project.build_system):
        for path in root.rglob(pattern):
            if path.is_file() and not _is_under_skipped(path, skipped):
                candidates.append(path)
    candidates.extend(
        iter_sources(root, cfg.project.sources, cfg.project.excludes))
    result: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return result


def check_staleness(db_path: Path, cfg: Config) -> StaleInfo:
    """比对编译数据库与项目输入文件的修改时间。

    Args:
        db_path (Path): compile_commands.json 路径。
        cfg (Config): 完整配置对象。

    Returns:
        StaleInfo: 新鲜度比对结果；数据库不存在时 ``stale=False``。
    """
    try:
        db_mtime = db_path.stat().st_mtime
    except OSError:
        return StaleInfo()
    newest_path: Path | None = None
    newest_mtime: float | None = None
    for path in project_input_files(cfg):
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
