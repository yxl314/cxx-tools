# -*- coding: utf-8 -*-
"""``make -n -B`` 干跑日志的 UTF-8 原生解析。

外部工具（compiledb 等）按非 UTF-8 解码 make 输出，工作区路径含中文时会生成
乱码数据库；这里自己解析干跑日志文本，绕开外部工具的解码缺陷。两个解析口径：

* :func:`parse_make_dry_run`（严格）：只保留"编译器命令 + 真实存在的 C/C++
  源文件"，输出绝对路径，供 audit 生成可立即消费的数据库；
* :func:`parse_make_compile_commands`（宽松）：保留命令行里源文件的原始写法，
  供 standardize 之后按构建目录约定回填。

本模块只做纯文本解析，不执行命令：``make`` 由调用方运行后把输出文本传进来。
递归 make 的目录跟踪以英文 ``Entering/Leaving directory`` 提示为契约，调用方
应用 ``LC_ALL=C``/``LANG=C`` 运行 make（:func:`.generate.generate_native_database`
已这样做）；解析器对已捕获的非英文日志另有不依赖翻译文案的兜底。
"""

import os
import posixpath
import re
from pathlib import Path

from .. import host
from ..paths import is_absolute_path
from ..process import split_args
from .constants import SOURCE_SUFFIXES, TRANSLATION_UNIT_SUFFIXES


# ---- make -n -B 日志解析 ----
#
# GNU make -n 下递归 make 会打印进入/离开子目录的提示，用来跟踪编译目录。
# 英文 locale 的形态是解析契约：``make[1]: Entering directory '/path'``。
# 其它 locale 的动词是 gettext 翻译文案（中文 ``进入目录“/path”``），不能当
# 契约，因此调用方运行 make 时固定 LC_ALL/LANG=C（见
# :func:`.generate.generate_native_database`）。对已经捕获的非英文日志保留
# 一个不依赖翻译文案的兜底：``make[N]:`` 消息里带绝对引号路径时，按目录栈
# 推断方向（与栈顶相同即 Leaving，否则 Entering）。兜底必须排除 C-locale 的
# 普通消息（时钟偏移警告等也带引号绝对路径，但不是目录提示），否则目录栈被
# 污染、后续条目 directory 写错。
_MAKE_DIRECTORY_RE = re.compile(
    r"^make(?:\[\d+\])?: (?P<direction>Entering|Leaving) directory "
    r"['\"`\u2018\u201c\u201e\u00ab](?P<path>.*?)"
    r"['\"`\u2019\u201d\u201c\u201e\u00bb]$")
_MAKE_MESSAGE_RE = re.compile(r"^make(?:\[\d+\])?: ")
_QUOTED_PATH_RE = re.compile(
    r"['\"`\u2018\u201c\u201e\u00ab](?P<path>[^'\"`\u2018\u2019\u201c\u201d"
    r"\u201e\u00ab\u00bb]+)['\"`\u2019\u201d\u201c\u201e\u00bb]")

# C-locale 的 make 普通消息（msgid 固定为英文，不随翻译变化）不是目录提示：
# 时钟偏移警告 ``Warning: File '/abs/x.o' has modification time ...`` 同样带
# 引号绝对路径。兜底只服务非英文 locale 的目录提示，命中这些文案直接排除。
_MAKE_NON_DIRECTORY_MARKERS = (
    "***", "Warning:", "warning:", "Error ", "Stop.",
    "Nothing to be done", "is up to date", "No rule to make target",
    "modification time", "Clock skew", "Circular", "Deleting file",
    "recipe for target", "jobserver", "unterminated variable reference",
)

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

    ``cd`` 只接受一个目标。Windows 的 make 不给 recipe 里的路径加引号：
    构建目录含空格（``D:\\Program Files\\...``）时目标会被空白切成多段，
    因此 Windows 上把剩余 token 用单个空格拼回完整目录；POSIX 保持"取第一个
    token"的原有语义。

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
        if host.is_windows():
            # cd 的目标是剩余全部 token（含空格路径被空白拆开的部分）。
            return " ".join(tokens[index:])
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


def _truncate_shell_tokens(tokens: list[str]) -> list[str]:
    """截掉命令之后的 shell 控制符与重定向 token。

    ``g++ -c a.cpp > /dev/null 2>&1`` 这类 recipe 既会进严格口径、也会进宽松
    口径；重定向之后的内容不是编译器 argv（``>``/``2>&1`` 会让 clang-tidy
    当成非法参数），两个口径共用这一份截断逻辑。

    Args:
        tokens (list[str]): 一段命令的 token 列表。

    Returns:
        list[str]: 截断后的 token 列表（可能为空）。
    """
    for index, token in enumerate(tokens):
        if token in _TRUNCATE_TOKENS or _REDIRECT_PATTERN.match(token):
            return tokens[:index]
    return list(tokens)


def _as_posix_directory(value) -> str:
    """把目录提示值归一化成正斜杠路径（兜底方向推断用）。

    不依赖 ``os.path`` 的平台语义：make 日志里的路径风格随平台/驱动方式变化，
    POSIX 上也可能要比较 Windows 风格路径。

    Args:
        value (object): 目录提示值（POSIX/Windows 混合风格）。

    Returns:
        str: 归一化后的正斜杠路径。
    """
    return posixpath.normpath(str(value).strip().replace("\\", "/"))


def _same_directory(left, right) -> bool:
    """判断两个 make 目录提示值是否指向同一目录。

    只用于非英文 locale 的兜底方向推断：目录字符串可能一个带尾分隔符、
    一个不带，归一化后按大小写不敏感比较（Windows 语义；POSIX 上误配概率可忽略）。

    Args:
        left (object): 目录提示值。
        right (object): 另一个目录提示值。

    Returns:
        bool: 归一化后相同时返回 True。
    """
    try:
        return _as_posix_directory(left).casefold() == _as_posix_directory(
            right).casefold()
    except (OSError, ValueError):
        return False


def _is_child_directory(path, parent) -> bool:
    """判断 ``path`` 是否是 ``parent`` 的子目录（兜底方向推断用）。

    Args:
        path (object): 候选目录路径。
        parent (object): 父目录路径。

    Returns:
        bool: ``path`` 位于 ``parent`` 之下时返回 True。
    """
    try:
        child = _as_posix_directory(path).casefold()
        base = _as_posix_directory(parent).casefold().rstrip("/")
    except (OSError, ValueError):
        return False
    if not base or base == ".":
        return False
    return child.startswith(base + "/")


def _quoted_message_path(line: str, current=None) -> str | None:
    """从 ``make[N]:`` 消息里取引号路径（非英文目录提示的通用兜底）。

    GNU make 的目录提示在非英文 locale 下只有动词是翻译文案，引号路径本身
    仍是绝对目录。兜底不能把所有带引号绝对路径的 make 消息都当目录提示：
    C-locale 的时钟偏移警告 ``Warning: File '/abs/x.o' has modification time
    ...`` 同样带引号绝对路径，误判会污染目录栈（后续条目 directory 被写成
    该文件、严格口径丢条目）。因此依次排除：

    1. C-locale 已知普通消息（``_MAKE_NON_DIRECTORY_MARKERS``，msgid 固定英文，
       时钟偏移/up to date/No rule to make target/*** 错误等；只检查引号路径
       之外的文案，避免目录名含 "Error " 等子串时误杀）；
    2. 路径存在但不是目录（文件类警告引用的是文件）；
    3. 路径不存在（日志来自别处）时，只有行内含非 ASCII 翻译文案/本地化引号、
       且与当前目录是同一/子孙关系才作为弱信号接受。

    Args:
        line (str): 一行 ``make -n`` 输出（已 strip）。
        current (object | None): 当前目录栈顶；None 时跳过父子关系检查。

    Returns:
        str | None: 消息里的绝对目录路径；不是目录提示时返回 None。
    """
    if not _MAKE_MESSAGE_RE.match(line):
        return None
    match = _QUOTED_PATH_RE.search(line)
    if not match:
        return None
    path = match.group("path").strip()
    # 黑名单只看引号路径之外的文案，避免目录名恰好含 "Warning:"/"Error " 等
    # 子串时误杀真实目录提示。
    message_text = line[:match.start()] + line[match.end():]
    if any(marker in message_text
           for marker in _MAKE_NON_DIRECTORY_MARKERS):
        return None
    absolute = (path.startswith(("/", "\\"))
                or (len(path) > 2 and path[1] == ":" and path[2] in "/\\"))
    if not absolute:
        return None
    # 目录提示引用的路径是目录；已存在但不是目录时一定是文件类消息。
    if os.path.exists(path):
        return path if os.path.isdir(path) else None
    # 路径已不存在（日志来自别的机器/构建目录已删除）：只接受非英文文案
    # （翻译动词或本地化引号，够成非 ASCII 行）+ 与当前目录同一/子孙关系的
    # 弱信号。
    if line.isascii():
        return None
    if current is not None and not (
            _same_directory(path, current)
            or _is_child_directory(path, current)):
        return None
    return path


def _iter_recipe_commands(text: str, start_directory):
    """按 make 语义逐条产出编译候选命令段。

    统一处理续行合并、``make[1]: Entering/Leaving directory`` 目录跟踪、
    recipe 前缀剥离、``cd`` 前缀、shell 控制符与重定向截断；两个工具的解析器
    共用这套迭代逻辑，只在"怎样从命令段生成条目"上不同。目录跟踪以英文
    提示为契约（调用方固定 LC_ALL=C），非英文日志按引号路径 + 目录栈兜底
    （C-locale 警告等"引号绝对路径"消息由 :func:`_quoted_message_path` 排除）。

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
            if match.group("direction") == "Entering":
                directories.append(match.group("path"))
            elif len(directories) > 1:
                directories.pop()
            continue
        hint = _quoted_message_path(stripped, directories[-1])
        if hint is not None:
            # 非英文 locale 的目录提示：翻译文案不可用，按目录栈推断方向
            # （与栈顶相同即离开，否则进入）。调用方固定 LC_ALL=C 时走不到这里。
            if (len(directories) > 1
                    and _same_directory(directories[-1], hint)):
                directories.pop()
            else:
                directories.append(hint)
            continue
        tokens = _recipe_tokens(stripped)
        if not tokens:
            continue
        line_directory = directories[-1]
        for segment in _split_segments(tokens):
            segment = _truncate_shell_tokens(segment)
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
    command = _truncate_shell_tokens(tokens[start:])
    return command or None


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


def _find_source(command: list[str], cwd: Path, root: Path | None):
    """在编译命令参数里定位源文件。

    先按原口径取"最后一个单独就能解析成翻译单元的非选项 token"。Windows 的
    make 不给含空格的路径加引号（构建目录落在 ``Program Files`` 下很常见），
    源文件会被空白切成多段：单 token 解析失败时再尝试把连续 token 用单个空格
    拼回，仍要求拼出的路径真实存在且后缀是翻译单元。拼接只在 Windows 启用，
    POSIX 的解析口径不变。

    Args:
        command (list[str]): 从编译器开始的纯编译命令 token。
        cwd (Path): recipe 的工作目录。
        root (Path | None): 项目根目录，作为相对路径的第二候选。

    Returns:
        tuple[int, int, Path] | None: 源文件在 ``command`` 里的起始下标、
        占用的 token 数、解析出的真实路径；找不到时为 None。
    """
    for index in range(len(command) - 1, -1, -1):
        token = command[index]
        if token.startswith("-"):
            continue
        resolved = _resolve_source(token, cwd, root)
        if resolved is not None:
            return index, 1, resolved
    if not host.is_windows():
        return None
    suffixes = tuple(TRANSLATION_UNIT_SUFFIXES)
    for start in range(len(command) - 1, -1, -1):
        if command[start].startswith("-"):
            continue
        joined = command[start]
        for end in range(start + 1, len(command)):
            fragment = command[end]
            if fragment.startswith("-"):
                # 后面的 token 是选项/别的参数，不再是同一个路径的片段。
                break
            joined += " " + fragment
            if not joined.lower().endswith(suffixes):
                continue
            resolved = _resolve_source(joined, cwd, root)
            if resolved is not None:
                return start, end - start + 1, resolved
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
        found = _find_source(command, cwd, root)
        if found is None:
            continue
        source_start, source_tokens, file_path = found
        arguments = list(command)
        if source_tokens > 1:
            # Windows 上被空白拆开的路径还原成单个参数，条目保持自洽：
            # 否则 clang-tidy 会把后面的片段当成额外输入文件。
            arguments[source_start:source_start + source_tokens] = [
                " ".join(command[source_start:source_start + source_tokens])]
        output = None
        for index, token in enumerate(arguments):
            if token == "-o" and index + 1 < len(arguments):
                output = arguments[index + 1]
        entry = {
            "directory": str(cwd),
            "file": str(file_path),
            "arguments": arguments,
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
