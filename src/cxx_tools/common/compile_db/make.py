# -*- coding: utf-8 -*-
"""``make -n -B`` 干跑日志的 UTF-8 原生解析。

外部工具（compiledb 等）按非 UTF-8 解码 make 输出，工作区路径含中文时会生成
乱码数据库；这里自己解析干跑日志文本，绕开外部工具的解码缺陷。两个解析口径：

* :func:`parse_make_dry_run`（严格）：只保留"编译器命令 + 真实存在的 C/C++
  源文件"，输出绝对路径，供 audit 生成可立即消费的数据库；
* :func:`parse_make_compile_commands`（宽松）：保留命令行里源文件的原始写法，
  供 standardize 之后按构建目录约定回填。

本模块只做纯文本解析，不执行命令：``make`` 由调用方运行后把输出文本传进来。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ..paths import is_absolute_path
from ..process import split_args
from .constants import SOURCE_SUFFIXES, TRANSLATION_UNIT_SUFFIXES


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
