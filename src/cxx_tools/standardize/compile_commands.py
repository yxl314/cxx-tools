# -*- coding: utf-8 -*-
"""生成/校验 compile_commands.json：cmake、qmake、原生解析、bear/compiledb。"""

import json
import os
import re
import shlex
import shutil

from cxx_tools.common.paths import is_absolute_path

from ..common import host
from .discover import SOURCE_SUFFIXES
from .errors import StandardizeError
from .tool_run import run_tool


def _make_executable(cfg):
    """返回 make 的可执行文件名。

    配置缺省值是 ``make``（为了模板和文档保持简单），Windows 上没有这个
    名字、只有 ``mingw32-make``/``make``/``jom``/``nmake``；缺省值在
    Windows 上换成平台实际的 make 实现。显式配置的值原样使用——``make``
    这个缺省值与显式写 ``make`` 无法区分，Windows 上都会平台化。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: make 可执行文件名。
    """
    name = cfg["make"]
    if name == "make" and host.is_windows():
        return host.default_make()
    return name


# clang-tidy 基于 clang，不认 GCC 的私有参数。这些参数与静态分析无关，
# 但 clang 前端遇到不认识的参数会以 clang-diagnostic-error 拒绝整份编译
# 命令，导致该文件 tidy 100% 失败。所列参数来自 MinGW GCC（win32-g++）和
# 部分 GCC 专有开关，POSIX/Windows 都可能出现，清洗必须在两个平台都生效。
_GCC_ONLY_ARGUMENTS = ("-fno-keep-inline-dllexport", "-mthreads")
_GCC_ONLY_PREFIXES = ("-Wa,",)


def _is_gcc_only(argument):
    """判断参数是否只对 GCC 有意义。

    Args:
        argument (str): 编译命令里的一个参数。

    Returns:
        bool: 需要从 clang-tidy 数据库里剔除时返回 True。
    """
    if argument in _GCC_ONLY_ARGUMENTS:
        return True
    return any(argument.startswith(prefix) for prefix in _GCC_ONLY_PREFIXES)


def _is_pch_include(value, directory):
    """判断 ``-include`` 的值是否指向 qmake 生成的 PCH（gcc ``.gch``）。

    qmake 打开 ``precompile_header`` 后会给每条编译命令追加
    ``-include <TARGET>``（``<TARGET>`` 是 .pro 里的 TARGET，如 ``myapp``），
    并把预编译头输出成构建目录下的 ``<TARGET>.gch`` 目录/文件。clang 不认
    gcc 的目录式 PCH，会报 ``'<TARGET>' file not found`` 并放弃整份命令。

    判断必须保守，不能误删用户真实头文件的 ``-include``：

    - 值本身指向 ``.gch``，或同级存在 ``<值>.gch`` 文件/目录 → PCH；
    - 值解析到的路径存在（用户真实头文件等）→ 保留；
    - 值不存在、且基名没有扩展名（形如 qmake TARGET 的裸名字）→ PCH；
      带扩展名但找不到的文件（例如靠 ``-I`` 找到的 ``QtCore/qglobal.h``）
      保持原样，不按 PCH 处理。

    Args:
        value (str): ``-include`` 后面的值。
        directory (str): 该条编译命令的目录（``directory`` 字段），用于解析
            相对路径。

    Returns:
        bool: 是 qmake 生成的 PCH 引用时返回 True。
    """
    if not isinstance(value, str) or not value or value.startswith("-"):
        return False
    if is_absolute_path(value):
        path = os.path.normpath(value)
    else:
        path = os.path.normpath(os.path.join(directory, value))
    if path.endswith(".gch"):
        return True
    if os.path.isdir(path + ".gch") or os.path.isfile(path + ".gch"):
        return True
    if os.path.exists(path):
        return False
    basename = os.path.basename(value).rstrip("/" + os.sep)
    return bool(basename) and "." not in basename


def _filter_arguments(arguments, directory):
    """剔除 clang 不认识的 GCC 专有参数和 qmake PCH 引用。

    Args:
        arguments (list): 编译命令参数列表；非字符串元素原样保留。
        directory (str): 该条编译命令的目录，用于判断 ``-include`` 路径。

    Returns:
        list: 过滤后的参数列表。
    """
    result = []
    index = 0
    total = len(arguments)
    while index < total:
        argument = arguments[index]
        if not isinstance(argument, str):
            result.append(argument)
            index += 1
            continue
        if (argument == "-include" and index + 1 < total
                and _is_pch_include(arguments[index + 1], directory)):
            # 连同后面的值一起丢掉，避免把已剔除的 -include 留在命令里。
            index += 2
            continue
        if not _is_gcc_only(argument):
            result.append(argument)
        index += 1
    return result


def _filter_command(command, directory):
    """从单个命令行字符串里剔除 GCC 专有参数和 qmake PCH 引用。

    只在数据库是 ``command`` 字符串形态时使用（compiledb 默认输出
    ``arguments`` 列表）；按空白分词即可，本项目与 Qt 的路径不含空格。

    Args:
        command (str): 完整的编译命令字符串。
        directory (str): 该条编译命令的目录，用于判断 ``-include`` 路径。

    Returns:
        str: 过滤后的命令字符串。
    """
    return " ".join(
        part for part in _filter_arguments(command.split(), directory)
        if isinstance(part, str))


def prepare_tidy_compile_commands(compile_dir):
    """返回 clang-tidy 可直接使用的编译数据库目录。

    clang-tidy 基于 clang，不认 GCC 专有参数和 qmake ``precompile_header``
    生成的 ``-include <TARGET>``（gcc ``.gch`` 目录）。这类内容会让整份编译
    命令以 clang-diagnostic-error 失败。这里在**两个平台**上都尝试清洗：需要
    清洗时在 ``clang-tidy-db/`` 生成一份副本给 clang-tidy 用，原始
    ``compile_commands.json`` 保持不动；没有需要清洗的参数时直接返回原目录，
    不产生副作用。

    Args:
        compile_dir (str | None): 原始 compile_commands.json 所在目录。

    Returns:
        str | None: 供 clang-tidy 使用的目录；无需处理时原样返回。
    """
    if compile_dir is None:
        return compile_dir
    source = os.path.join(compile_dir, "compile_commands.json")
    if not os.path.isfile(source):
        return compile_dir
    try:
        with open(source, "r", encoding="utf-8") as stream:
            entries = json.load(stream)
    except (OSError, ValueError):
        return compile_dir
    if not isinstance(entries, list):
        return compile_dir

    cleaned_entries = []
    changed = False
    for entry in entries:
        if not isinstance(entry, dict):
            cleaned_entries.append(entry)
            continue
        directory = entry.get("directory")
        if not isinstance(directory, str) or not directory:
            directory = compile_dir
        current = dict(entry)
        arguments = entry.get("arguments")
        if isinstance(arguments, list):
            filtered = _filter_arguments(arguments, directory)
            if filtered != arguments:
                current["arguments"] = filtered
                changed = True
        elif isinstance(entry.get("command"), str):
            filtered_command = _filter_command(entry["command"], directory)
            if filtered_command != entry["command"]:
                current["command"] = filtered_command
                changed = True
        cleaned_entries.append(current)
    if not changed:
        return compile_dir

    target_dir = os.path.join(compile_dir, "clang-tidy-db")
    target = os.path.join(target_dir, "compile_commands.json")
    try:
        if not os.path.isdir(target_dir):
            os.makedirs(target_dir)
        with open(target, "w", encoding="utf-8") as stream:
            json.dump(cleaned_entries, stream, ensure_ascii=False, indent=2)
    except OSError as exc:
        print("[cxx-standardize] cannot write {0}: {1}".format(target, exc))
        return compile_dir
    return target_dir


# pip 装的 clang-tidy 是 MSVC 目标构建；直接喂 MinGW 的编译数据库时，clang
# 会把 MSVC 的头文件当标准库，出现大量 clang-diagnostic-error / 误报告警。
# Windows 上统一补一个 GNU 目标，让 clang 按 MinGW 的 libstdc++ 解析。
TIDY_TARGET_ARGUMENT = "--extra-arg=--target=x86_64-w64-windows-gnu"


# ---- 编译数据库健全性校验 ----
#
# 外部工具（compiledb 等）的产物没有校验：路径含中文时 UTF-8 字节会被按
# latin-1 解码成 mojibake，`-I`/`-o` 指向不存在的目录，问题直到 clang-tidy
# 才以"框架头文件 file not found"暴露。这里在生成/找到数据库后统一校验。

# latin-1 乱码特征：UTF-8 多字节序列被按单字节（latin-1）解码后，会留下
# 正常路径几乎不会出现的字符分布：
#   * C1 控制字符 U+0080..U+009F 直接判定损坏；
#   * U+00A0..U+00BF 连续出现两个及以上（UTF-8 续字节被解码的典型特征）
#     判定损坏；
#   * U+00C2/U+00C3 后紧跟高位字符（UTF-8 双字节字符被解码）判定损坏；
#   * U+FFFD 说明解码时已发生替换。
# 合法的重音字符（é、ü、ñ 等 U+00C0 以上）和中文路径不会被误判。
_MOJIBAKE_C1_MAX = 0x9F
_MOJIBAKE_CONTINUATION_LOW = 0xA0
_MOJIBAKE_CONTINUATION_HIGH = 0xBF
_MOJIBAKE_CONTINUATION_MIN = 2
_MOJIBAKE_DOUBLE_BYTE_LEADS = (0xC2, 0xC3)
_PROBLEM_SAMPLE_LIMIT = 5


def _has_encoding_damage(text):
    """判断字符串是否带有 latin-1 乱码特征。

    按字符分布判断，不猜原文编码：合法重音字符（如 ``café.cpp``）与中文
    路径返回 False，真实的错位解码（如 ``cafÃ©``）返回 True。

    Args:
        text (object): 待检查的值；非字符串返回 False。

    Returns:
        bool: 带有 latin-1 乱码特征或 U+FFFD 时返回 True。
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


def _database_entry_directory(entry, compile_dir):
    """返回编译数据库条目的工作目录。

    Args:
        entry (dict): 单条编译数据库记录。
        compile_dir (str): 数据库所在目录；条目缺 directory 时用它。

    Returns:
        str: 绝对路径形式的目录。
    """
    directory = entry.get("directory") if isinstance(entry, dict) else None
    if not isinstance(directory, str) or not directory:
        directory = compile_dir
    if not is_absolute_path(directory):
        directory = os.path.abspath(directory)
    return directory


def _database_entry_tokens(entry):
    """返回条目的编译参数列表。

    ``arguments`` 优先；只有 ``command`` 字符串时按空白拆分（与
    :func:`_filter_command` 的限制一致：路径不含空格）。

    Args:
        entry (dict): 单条编译数据库记录。

    Returns:
        list[str]: 参数字符串列表。
    """
    if not isinstance(entry, dict):
        return []
    arguments = entry.get("arguments")
    if isinstance(arguments, list):
        return [item for item in arguments if isinstance(item, str)]
    command = entry.get("command")
    if isinstance(command, str):
        return command.split()
    return []


def _resolve_database_path(directory, value):
    """把数据库里的路径解析成用于存在性检查的规范化路径。

    Args:
        directory (str): 条目工作目录。
        value (str): 数据库里的路径（绝对或相对 directory）。

    Returns:
        str: 规范化后的路径。
    """
    if is_absolute_path(value):
        return os.path.normpath(value)
    return os.path.normpath(os.path.join(directory, value))


def _iter_include_directories(tokens):
    """从编译参数里取出 ``-I`` / ``-isystem`` 目录。

    Args:
        tokens (list[str]): 编译参数。

    Yields:
        str: include 目录值（可能是空串）。
    """
    index = 0
    total = len(tokens)
    while index < total:
        token = tokens[index]
        if token in ("-I", "-isystem"):
            if index + 1 < total:
                yield tokens[index + 1]
                index += 2
                continue
        elif token.startswith("-isystem") and len(token) > len("-isystem"):
            yield token[len("-isystem"):]
        elif token.startswith("-I") and len(token) > 2:
            yield token[2:]
        index += 1


def _append_problem(samples, value):
    """收集问题样例（去重 + 数量上限）。

    Args:
        samples (list[str]): 结果列表。
        value (str): 新样例。
    """
    if len(samples) < _PROBLEM_SAMPLE_LIMIT and value not in samples:
        samples.append(value)


def inspect_compile_commands(compile_dir):
    """校验编译数据库并返回问题摘要。

    校验项（对应"外部工具产物零校验"的已知问题）：

    - JSON 可读且顶层是数组；
    - 每条记录的 ``file`` 路径存在；
    - ``-I`` / ``-isystem`` 目录存在；
    - 路径/命令中是否出现 latin-1 乱码特征。

    缺失 file / include 目录只作为警告，不阻止继续使用数据库（外部生成器
    可能跳过部分产物）；发现乱码则说明数据库整体不可信，由调用方触发
    原生解析回退。

    Args:
        compile_dir (str | None): compile_commands.json 所在目录。

    Returns:
        dict: 含 ``readable``、``encoding_damaged``、``entries``、
        ``missing_files``、``missing_file_count``、``missing_include_dirs``、
        ``missing_include_dir_count`` 的报告。
    """
    report = {
        "readable": False,
        "encoding_damaged": False,
        "entries": 0,
        "missing_files": [],
        "missing_file_count": 0,
        "missing_include_dirs": [],
        "missing_include_dir_count": 0,
    }
    if compile_dir is None:
        return report
    path = os.path.join(compile_dir, "compile_commands.json")
    try:
        with open(path, "r", encoding="utf-8") as stream:
            entries = json.load(stream)
    except (OSError, ValueError):
        return report
    if not isinstance(entries, list):
        return report

    report["readable"] = True
    report["entries"] = len(entries)
    seen_include_dirs = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        directory = _database_entry_directory(entry, compile_dir)
        file_value = entry.get("file")
        command = entry.get("command")
        if (_has_encoding_damage(directory)
                or _has_encoding_damage(file_value)
                or _has_encoding_damage(command)):
            report["encoding_damaged"] = True
            return report
        arguments = entry.get("arguments")
        if isinstance(arguments, list):
            for item in arguments:
                if _has_encoding_damage(item):
                    report["encoding_damaged"] = True
                    return report
        if isinstance(file_value, str) and file_value:
            resolved = _resolve_database_path(directory, file_value)
            if not os.path.exists(resolved):
                report["missing_file_count"] += 1
                _append_problem(report["missing_files"], resolved)
        for include_dir in _iter_include_directories(
                _database_entry_tokens(entry)):
            if _has_encoding_damage(include_dir):
                report["encoding_damaged"] = True
                return report
            if not include_dir:
                continue
            resolved = _resolve_database_path(directory, include_dir)
            key = os.path.normcase(resolved)
            if key in seen_include_dirs:
                continue
            seen_include_dirs.add(key)
            if not os.path.isdir(resolved):
                report["missing_include_dir_count"] += 1
                _append_problem(report["missing_include_dirs"], resolved)
    return report


# ---- 内置原生解析器：按 UTF-8 解析 make -n -B 输出生成数据库 ----

# GNU make -n 下递归 make 会打印进入/离开子目录的提示，用来跟踪编译目录。
_MAKE_DIRECTORY_RE = re.compile(
    r"^make(?:\[\d+\])?: (Entering|Leaving) directory [`'](.*)['`]$")
_COMMAND_SEPARATORS = frozenset(("&&", "||", ";", "|"))


def _split_windows_command(line):
    """按 Windows/MSYS 命令行规则拆分 make -n 打印的一行命令。

    Windows 上 make（MinGW/MSYS2）打印的 recipe 常把含空格的路径用引号括
    起来，引号也可能出现在 token 中间（``-I"C:/Program Files/Qt/include"``）。
    ``shlex.split(posix=False)`` 只在引号位于 token 起始时才按分组处理，并
    保留引号字符：``-I"C:/Program Files/..."`` 会被拆成两段，无空格的
    ``-I"c:/Qt/include"`` 也会把引号带进 include 路径。

    这里手工扫描：空白只有在引号外才是分隔符；引号可在 token 任意位置开始、
    结束，引号本身不进入 token；反斜杠在 Windows 路径里是分隔符，原样保留
    （双引号内的 ``\\"`` 与 ``\\\\`` 按 shell 规则还原）。引号不配对时
    把剩余文本并进当前 token，不因个别坏行让整份数据库生成失败。

    Args:
        line (str): 一行命令。

    Returns:
        list[str]: 拆分后的 token。
    """
    tokens = []
    current = []
    quoted = False
    quote = None
    index = 0
    length = len(line)
    while index < length:
        char = line[index]
        if quote is not None:
            if char == quote:
                quote = None
            elif (quote == '"' and char == "\\"
                  and index + 1 < length and line[index + 1] in ('"', "\\")):
                current.append(line[index + 1])
                index += 1
            else:
                current.append(char)
        elif char in " \t":
            if current or quoted:
                tokens.append("".join(current))
                current = []
                quoted = False
        elif char in "\"'":
            quote = char
            quoted = True
        else:
            current.append(char)
        index += 1
    if current or quoted:
        tokens.append("".join(current))
    return tokens


def _split_shell_command(line):
    """按 shell 规则拆分 make -n 打印的一行命令。

    POSIX 用 ``shlex.split``；Windows 用 :func:`_split_windows_command`：
    MinGW/MSYS2 make 打印的路径可能带引号且反斜杠是路径分隔符，标准库的
    POSIX 分词会吞反斜杠，``posix=False`` 又不在 token 中间识别引号。
    POSIX 分词失败时退回空白分词，避免个别引号不配对让整份数据库生成失败。

    Args:
        line (str): 一行命令。

    Returns:
        list[str]: 拆分后的 token。
    """
    if host.is_windows():
        return _split_windows_command(line)
    try:
        return shlex.split(line, posix=True)
    except ValueError:
        return line.split()


def _looks_like_source_file(token):
    """判断 token 是否像 C/C++ 源文件参数。

    Args:
        token (str): 一个命令参数。

    Returns:
        bool: 以已知源文件后缀结尾且不是选项时返回 True。
    """
    if not token or token.startswith("-"):
        return False
    return token.lower().endswith(tuple(SOURCE_SUFFIXES))


def _compile_entry_from_tokens(tokens, directory):
    """把一段命令 token 转成编译数据库记录。

    Args:
        tokens (list[str]): 一段命令（到 &&、; 等分隔符为止）。
        directory (str): 该段命令的工作目录。

    Returns:
        dict | None: 编译记录；不是"编译一个源文件"的命令时返回 None。
    """
    if not tokens or "-c" not in tokens:
        return None
    sources = [token for token in tokens if _looks_like_source_file(token)]
    if not sources:
        return None
    return {
        "directory": directory,
        "file": sources[-1],
        "arguments": list(tokens),
    }


def parse_make_dry_run(output, directory):
    """解析 ``make -n -B`` 输出里的编译命令。

    只认包含 ``-c`` 且带 C/C++ 源文件参数的命令段，忽略链接命令、echo 和
    make 提示行；用 ``make[1]: Entering directory '...'`` 跟踪子目录，使
    递归 Makefile（qmake 子工程、CMake Unix Makefiles）的编译目录正确。

    Args:
        output (str): ``make -n -B`` 的 stdout。
        directory (str): make 的起始工作目录。

    Returns:
        list[dict]: 编译数据库记录（按首次出现顺序去重）。
    """
    entries = []
    seen = set()
    directories = [directory]

    def add(tokens, current_directory=None):
        if current_directory is None:
            current_directory = directories[-1]
        entry = _compile_entry_from_tokens(tokens, current_directory)
        if entry is None:
            return
        key = (entry["directory"], entry["file"],
               tuple(entry["arguments"]))
        if key in seen:
            return
        seen.add(key)
        entries.append(entry)

    def apply_cd(tokens, current_directory):
        """处理 ``cd <dir>`` 前缀，返回该行后续命令的工作目录。

        make -n 会把 ``cd /build/sub && g++ -c ...`` 原样打印；编译命令的
        实际 cwd 是 cd 后的目录，按起始目录解析会得到错误的 file/directory。
        cd 的作用范围是一条 recipe 行（每个 &&/; 链），行结束即失效。
        """
        if len(tokens) < 2 or tokens[0] != "cd":
            return current_directory
        target = tokens[1]
        if target.startswith("-"):
            return current_directory
        if is_absolute_path(target):
            return os.path.normpath(target)
        return os.path.normpath(os.path.join(current_directory, target))

    # make -n 可能把一条带反斜杠续行的编译命令按物理行打印，先按 shell
    # 语义合并续行，否则上下两半都识别不出完整的编译命令。
    logical_lines = []
    pending = ""
    for raw_line in output.splitlines():
        stripped = raw_line.rstrip()
        if stripped.endswith("\\"):
            pending += stripped[:-1].rstrip() + " "
            continue
        logical_lines.append(pending + stripped)
        pending = ""
    if pending:
        logical_lines.append(pending.rstrip())

    for line in logical_lines:
        line = line.strip()
        if not line:
            continue
        match = _MAKE_DIRECTORY_RE.match(line)
        if match:
            if match.group(1) == "Entering":
                directories.append(match.group(2))
            elif len(directories) > 1:
                directories.pop()
            continue
        segment = []
        line_directory = directories[-1]
        for token in _split_shell_command(line):
            if token in _COMMAND_SEPARATORS:
                line_directory = apply_cd(segment, line_directory)
                add(segment, line_directory)
                segment = []
            else:
                segment.append(token)
        line_directory = apply_cd(segment, line_directory)
        add(segment, line_directory)
    return entries


def _write_compile_commands(directory, entries):
    """把编译数据库写到 ``directory/compile_commands.json``（UTF-8）。

    Args:
        directory (str): 输出目录。
        entries (list[dict]): 编译记录。

    Returns:
        str: 写出的文件路径。

    Raises:
        OSError: 写入失败。
    """
    path = os.path.join(directory, "compile_commands.json")
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(entries, stream, ensure_ascii=False, indent=2)
    return path


def _generate_native(cfg):
    """用内置解析器把 ``make -n -B`` 输出转成 compile_commands.json。

    不经过 compiledb：compiledb 按非 UTF-8 解码 make 输出，工作区路径含
    中文时会生成 mojibake 数据库。这里由 run_tool 按 UTF-8 优先解码，再
    自行解析生成数据库。需要构建目录里已有 Makefile；没有时先用 qmake
    配置一次。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成的 compile_commands.json 所在目录；失败时 None。
    """
    if not _ensure_build_dir(cfg):
        return None
    makefile = os.path.join(cfg["build_dir"], "Makefile")
    if not os.path.isfile(makefile):
        project_file = _find_pro_file(cfg)
        if not project_file:
            print("[cxx-standardize] native parser: no Makefile in {0} and "
                  "no qmake project found".format(cfg["build_dir"]))
            return None
        qmake = shutil.which(cfg["qmake"])
        if qmake is None:
            print("[cxx-standardize] qmake not found: {0}".format(cfg["qmake"]))
            return None
        print("[cxx-standardize] generating compile_commands.json with qmake "
              "(native parser)")
        command = [qmake]
        command.extend(cfg.get("qmake_args") or [])
        command.append(project_file)
        code, _stdout, stderr = run_tool(command, cfg["build_dir"])
        if code != 0:
            print("[cxx-standardize] qmake failed")
            if stderr.strip():
                print(stderr.strip())
            return None
    make_name = _make_executable(cfg)
    make = shutil.which(make_name)
    if make is None:
        print("[cxx-standardize] native parser: make not found: {0}".format(
            make_name))
        return None
    code, stdout, stderr = run_tool([make, "-n", "-B"], cfg["build_dir"])
    if code != 0:
        print("[cxx-standardize] native parser: {0} -n -B failed".format(
            make_name))
        if stderr.strip():
            print(stderr.strip())
        return None
    entries = parse_make_dry_run(stdout, cfg["build_dir"])
    if not entries:
        print("[cxx-standardize] native parser: no compile commands found in "
              "the make dry-run output")
        return None
    try:
        _write_compile_commands(cfg["build_dir"], entries)
    except OSError as exc:
        print("[cxx-standardize] cannot write compile_commands.json: {0}"
              .format(exc))
        return None
    print("[cxx-standardize] native parser generated compile_commands.json "
          "with {0} entries".format(len(entries)))
    return cfg["build_dir"]


# 编译数据库里第一条命令的编译器是这些名字时视为 GNU/MinGW 工具链。
_GNU_COMPILERS = frozenset(("g++", "gcc", "cc", "c++", "clang++", "clang"))

_MSVC_COMPILER = "cl"


def _database_compiler(compile_dir):
    """返回编译数据库第一条命令的编译器基名（小写，去掉 .exe）。

    Args:
        compile_dir (str): compile_commands.json 所在目录。

    Returns:
        str: 编译器基名；数据库缺失、损坏或格式不认识时返回空串。
    """
    path = os.path.join(compile_dir, "compile_commands.json")
    try:
        with open(path, "r", encoding="utf-8") as stream:
            entries = json.load(stream)
    except (OSError, ValueError):
        return ""
    if not isinstance(entries, list) or not entries:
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
        parts = _split_shell_command(entry["command"])
        compiler = parts[0] if parts else ""
    else:
        compiler = ""
    if not isinstance(compiler, str):
        return ""
    base = os.path.basename(compiler).lower()
    if base.endswith(".exe"):
        base = base[:-len(".exe")]
    return base


def tidy_target_arguments(compile_dir, extra_args):
    """返回 Windows 上要追加给 clang-tidy 的目标参数列表。

    pip 版 clang-tidy 默认按 MSVC 目标解析标准库；工程的编译数据库来自
    MinGW 的 g++ 时，两者混用会把 MSVC 头文件当标准库。这里在 Windows 上
    补 ``--extra-arg=--target=x86_64-w64-windows-gnu``：

    - 数据库里的编译器是 GNU 系（g++/gcc/clang 等）→ 追加；
    - 推断不出编译器（数据库缺失/损坏）→ 也追加，让 GNU 目标成为缺省；
    - 编译器是 MSVC（cl）→ 不追加；
    - 用户 ``tidy_extra_args`` 里已经写了 ``--target`` → 不重复追加。

    POSIX 上恒返回空列表（行为与旧版完全一致）。

    Args:
        compile_dir (str | None): compile_commands.json 所在目录。
        extra_args (list[str] | None): 用户配置的额外 clang-tidy 参数。

    Returns:
        list[str]: 要追加的参数。
    """
    if not host.is_windows() or compile_dir is None:
        return []
    configured = " ".join(extra_args or [])
    if "--target" in configured:
        return []
    compiler = _database_compiler(compile_dir)
    if compiler == _MSVC_COMPILER:
        return []
    return [TIDY_TARGET_ARGUMENT]


def _generate_compiledb(cfg, compiledb):
    """用 compiledb 的旧版 CLI 直接生成 compile_commands.json。

    只有旧版 compiledb（0.9 及更早）接受"临时替换 make"的
    ``compiledb -n make``。0.10.7 起改成解析构建日志（``-p 日志``），不再
    接受任意命令；日志解析已改为内置原生解析器（见
    :func:`_generate_native`），不再把 make 输出交给 compiledb——新版
    compiledb 按非 UTF-8 解码日志，中文路径会变成 mojibake。

    Args:
        cfg (dict): 完整配置。
        compiledb (str): compiledb 可执行文件。

    Returns:
        bool: 生成成功返回 True。
    """
    make_name = _make_executable(cfg)
    code, _stdout, _stderr = run_tool(
        [compiledb, "-n", make_name], cfg["build_dir"])
    if code == 0 and _compile_commands_in(cfg["build_dir"]):
        return True
    print("[cxx-standardize] compiledb dry-run did not generate "
          "compile_commands.json; using the built-in native parser")
    return False


def _compile_commands_in(directory):
    """返回目录中的 compile_commands.json。

    Args:
        directory (str): 待查找目录。

    Returns:
        str | None: 文件路径；不存在时为 None。
    """
    path = os.path.join(directory, "compile_commands.json")
    if os.path.isfile(path):
        return path
    return None


def find_compile_commands(cfg):
    """查找 compile_commands.json 并返回所在目录。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 文件所在目录；未找到时为 None。
    """
    root = cfg["root"]
    candidates = [
        cfg["build_dir"],
        root,
        os.path.join(root, "build"),
        os.path.join(root, "build", "ci"),
    ]
    seen = set()
    for directory in candidates:
        directory = os.path.abspath(directory)
        if directory in seen:
            continue
        seen.add(directory)
        path = _compile_commands_in(directory)
        if path:
            return directory
    return None


# 编译数据库新鲜度：外部预生成的 compile_commands.json 可能滞后于工程
# 文件 / 源文件。比较对象是 .pro / CMakeLists.txt 与本次发现的源文件；
# 严格"比数据库新"才算陈旧，相等不算，避免文件系统时间精度或生成顺序造成
# 每次都误报。
def _database_input_paths(cfg, sources):
    """返回参与编译数据库新鲜度比对的输入文件。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件列表。

    Returns:
        list[str]: 存在的工程文件（.pro/CMakeLists.txt）与源文件路径。
    """
    paths = []
    project_file = cfg.get("project_file")
    if project_file:
        paths.append(project_file)
    root = cfg.get("root")
    if isinstance(root, str) and root:
        try:
            names = os.listdir(root)
        except OSError:
            names = []
        for name in sorted(names):
            if name.endswith(".pro"):
                paths.append(os.path.join(root, name))
        cmake = os.path.join(root, "CMakeLists.txt")
        if os.path.isfile(cmake):
            paths.append(cmake)
    paths.extend(sources or [])
    return [path for path in paths if os.path.isfile(path)]


def find_stale_database_input(cfg, compile_dir, sources=None):
    """返回比编译数据库更新的输入文件，用于判断数据库是否陈旧。

    只比较工程文件与本次发现的源文件，并且严格大于数据库修改时间才算陈旧；
    mtime 相等（同秒内生成、文件系统精度有限）不判陈旧，避免每次运行都误报。

    Args:
        cfg (dict): 完整配置。
        compile_dir (str): compile_commands.json 所在目录。
        sources (list[str] | None): 本次发现的待处理源文件列表。

    Returns:
        str | None: 比数据库新的最新一个输入文件；数据库不存在或不陈旧时
        为 None。
    """
    database = os.path.join(compile_dir, "compile_commands.json")
    try:
        newest_mtime = os.stat(database).st_mtime
    except OSError:
        return None
    database_abs = os.path.abspath(database)
    stale = None
    for path in _database_input_paths(cfg, sources):
        if os.path.abspath(path) == database_abs:
            continue
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            continue
        if mtime > newest_mtime:
            stale = path
            newest_mtime = mtime
    return stale


def _database_regeneration_command(cfg):
    """返回重新生成编译数据库的建议命令。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 建议命令；推断不出构建系统时为 None。
    """
    root = cfg.get("root", ".")
    project_file = cfg.get("project_file")
    if project_file:
        return "qmake -after CONFIG-=precompile_header {0} && make -n -B".format(
            project_file)
    if isinstance(root, str):
        try:
            names = sorted(os.listdir(root))
        except OSError:
            names = []
        pro_files = [name for name in names if name.endswith(".pro")]
        if len(pro_files) == 1:
            return ("qmake -after CONFIG-=precompile_header {0} && "
                    "make -n -B".format(os.path.join(root, pro_files[0])))
        if os.path.isfile(os.path.join(root, "CMakeLists.txt")):
            return ("cmake -S {0} -B {1} "
                    "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON".format(
                        root, cfg.get("build_dir", "build")))
    return None


def _warn_stale_database(cfg, compile_dir, newer):
    """打印编译数据库陈旧警告和建议命令。

    Args:
        cfg (dict): 完整配置。
        compile_dir (str): compile_commands.json 所在目录。
        newer (str): 比数据库新的输入文件。
    """
    database = os.path.join(compile_dir, "compile_commands.json")
    print("[cxx-standardize] WARNING: compile database may be stale: "
          "{0} is older than {1}".format(database, newer))
    suggestion = _database_regeneration_command(cfg)
    if suggestion:
        print("[cxx-standardize]   regenerate it with: {0}".format(suggestion))
    else:
        print("[cxx-standardize]   regenerate it with your build system")


def _ensure_build_dir(cfg):
    """创建 build_dir。

    Args:
        cfg (dict): 完整配置。

    Returns:
        bool: 创建成功或目录已存在时返回 True。
    """
    build_dir = cfg["build_dir"]
    if not os.path.isdir(build_dir):
        try:
            os.makedirs(build_dir)
        except OSError as exc:
            print("[cxx-standardize] cannot create build dir: {0}".format(exc))
            return False
    return True


def _generate_cmake(cfg):
    """用 CMake configure 生成 compile_commands.json。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成文件所在目录；未生成时为 None。
    """
    cmake_file = os.path.join(cfg["root"], "CMakeLists.txt")
    if not os.path.isfile(cmake_file):
        return None
    cmake = shutil.which(cfg["cmake"])
    if cmake is None:
        print("[cxx-standardize] cmake not found")
        return None
    if not _ensure_build_dir(cfg):
        return None
    command = [
        cmake, "-S", cfg["root"], "-B", cfg["build_dir"],
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
    ]
    command.extend(cfg.get("cmake_args") or [])
    print("[cxx-standardize] generating compile_commands.json with CMake")
    code, stdout, stderr = run_tool(command, cfg["root"])
    if code != 0:
        print("[cxx-standardize] cmake configure failed")
        if stderr.strip():
            print(stderr.strip())
        return None
    if _compile_commands_in(cfg["build_dir"]):
        return cfg["build_dir"]
    return None


def _find_pro_file(cfg):
    """查找 qmake 工程文件。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: ``.pro`` 文件路径；找不到时为 None。

    Raises:
        StandardizeError: 项目根目录有多个 ``.pro`` 且未配置
            ``standardize.project_file``。
    """
    if cfg.get("project_file"):
        return cfg["project_file"]
    candidates = sorted(
        item for item in os.listdir(cfg["root"])
        if item.endswith(".pro") and
        os.path.isfile(os.path.join(cfg["root"], item)))
    if len(candidates) == 1:
        return os.path.join(cfg["root"], candidates[0])
    if len(candidates) > 1:
        raise StandardizeError(
            "multiple .pro files; set standardize.project_file: " +
            ", ".join(candidates))
    return None


def _generate_qmake(cfg):
    """用 qmake 生成 compile_commands.json。

    先执行 qmake 配置，然后依次尝试：compiledb 旧版直接生成（不实际编译）
    → 内置原生解析器（``make -n -B``，不实际编译）→ bear + make（会真实
    构建一次）。原生解析器不依赖 compiledb，并按 UTF-8 处理输出，可避免
    中文路径被外部工具解码成乱码。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成文件所在目录；未生成时为 None。
    """
    project_file = _find_pro_file(cfg)
    if not project_file:
        return None
    qmake = shutil.which(cfg["qmake"])
    if qmake is None:
        message = "[cxx-standardize] qmake not found: {0}".format(cfg["qmake"])
        if host.is_windows():
            message += (
                "; checked {0} in PATH; set qmake explicitly in the config"
                .format(", ".join(host.WINDOWS_QMAKE_CANDIDATES)))
        print(message)
        return None
    compiledb = shutil.which(cfg["compiledb"])
    bear = shutil.which(cfg["bear"])
    make = shutil.which(_make_executable(cfg))
    if compiledb is None and make is None and bear is None:
        print("[cxx-standardize] qmake/make/compiledb/bear not found; cannot "
              "generate compile_commands.json")
        return None
    if not _ensure_build_dir(cfg):
        return None
    print("[cxx-standardize] generating compile_commands.json with qmake")
    # qmake 的参数（如 -after CONFIG-=precompile_header）必须放在工程文件
    # 之前，qmake 按出现顺序解析 -after 之后的变量赋值。
    command = [qmake]
    command.extend(cfg.get("qmake_args") or [])
    command.append(project_file)
    code, stdout, stderr = run_tool(command, cfg["build_dir"])
    if code != 0:
        print("[cxx-standardize] qmake failed")
        if stderr.strip():
            print(stderr.strip())
        return None

    if compiledb is not None and _generate_compiledb(cfg, compiledb):
        return cfg["build_dir"]

    if _generate_native(cfg):
        return cfg["build_dir"]

    if bear is not None:
        if make is None:
            print("[cxx-standardize] make not found")
            return None
        print("[cxx-standardize] falling back to bear + make (will build the project)")
        code, stdout, stderr = run_tool(
            [bear, "--", make], cfg["build_dir"])
        if code == 0 and _compile_commands_in(cfg["build_dir"]):
            return cfg["build_dir"]
        print("[cxx-standardize] bear could not generate compile_commands.json")
        if stderr.strip():
            print(stderr.strip())
    return None


def generate_compile_commands(cfg):
    """尝试根据项目类型自动生成 compile_commands.json。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成文件所在目录；生成失败时为 None。
    """
    generated = _generate_cmake(cfg)
    if generated:
        return generated
    generated = _generate_qmake(cfg)
    if generated:
        return generated
    # 构建目录里已有配置好的 Makefile 时（例如外部脚本先跑过 qmake），
    # 即使从工程文件推断不出构建系统，也可以直接用原生解析器生成数据库。
    makefile = os.path.join(cfg["build_dir"], "Makefile")
    if os.path.isfile(makefile):
        generated = _generate_native(cfg)
        if generated:
            return generated
    if not os.path.isfile(os.path.join(cfg["root"], "CMakeLists.txt")):
        print("[cxx-standardize] cannot detect CMake/qmake project for compile_commands.json")
    return None


def _report_database_problems(report):
    """输出 file / include 目录校验的警告，不阻止继续使用数据库。

    Args:
        report (dict): :func:`inspect_compile_commands` 的结果。
    """
    if report["missing_file_count"]:
        print("[cxx-standardize] warning: compile_commands.json has {0} "
              "entries whose file does not exist (e.g. {1})".format(
                  report["missing_file_count"],
                  report["missing_files"][0]))
    if report["missing_include_dir_count"]:
        print("[cxx-standardize] warning: compile_commands.json has {0} "
              "missing -I/-isystem directories (e.g. {1})".format(
                  report["missing_include_dir_count"],
                  report["missing_include_dirs"][0]))


def _print_database_damage_hint(compile_dir):
    """输出"数据库疑似编码损坏，改用原生解析"的明确提示。

    Args:
        compile_dir (str): 损坏数据库所在目录。
    """
    print("[cxx-standardize] compile_commands.json at {0} appears to be "
          "encoding-damaged (latin-1 mojibake in paths/commands); the "
          "database cannot be trusted for tidy".format(compile_dir))
    print("[cxx-standardize] regenerate it with the built-in native parser "
          "(make -n -B output parsed as UTF-8)"
          "（编译数据库疑似编码损坏，请改用原生解析生成）")


def _recover_compile_commands(cfg):
    """数据库不可用时用内置原生解析器重新生成。

    原生解析器优先（qmake 路径可绕开 compiledb 的非 UTF-8 解码缺陷）；
    没有 Makefile 时对 CMake 项目退回重新 configure。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 重新生成且校验通过的数据库目录；失败时 None。
    """
    if not cfg.get("auto_compile_commands", True):
        print("[cxx-standardize] auto_compile_commands is disabled; cannot "
              "regenerate the damaged database automatically")
        return None
    print("[cxx-standardize] falling back to the built-in native parser "
          "(make -n -B output parsed as UTF-8)")
    generated = _generate_native(cfg)
    if generated is None:
        # CMake 工程可能没有 Makefile（Ninja 等生成器），退回 CMake configure。
        generated = _generate_cmake(cfg)
    if generated is None:
        print("[cxx-standardize] native fallback failed; delete or fix the "
              "damaged compile_commands.json and regenerate it")
        return None
    report = inspect_compile_commands(generated)
    if not report["readable"] or report["encoding_damaged"]:
        print("[cxx-standardize] regenerated compile_commands.json is still "
              "unusable")
        return None
    return generated


def _checked_compile_commands(cfg, directory):
    """校验数据库；编码损坏时尝试原生回退。

    Args:
        cfg (dict): 完整配置。
        directory (str): 数据库所在目录。

    Returns:
        str | None: 可用的数据库目录；不可用且回退失败时为 None。
    """
    report = inspect_compile_commands(directory)
    if report["readable"] and not report["encoding_damaged"]:
        _report_database_problems(report)
        return directory
    if report["readable"]:
        _print_database_damage_hint(directory)
    else:
        print("[cxx-standardize] compile_commands.json is not valid JSON: {0}"
              .format(directory))
    return _recover_compile_commands(cfg)


def prepare_compile_commands(cfg, sources=None):
    """查找或生成 compile_commands.json，校验健全性并检查新鲜度。

    找到或生成数据库后都校验：JSON 可读、条目 ``file`` 存在、
    ``-I``/``-isystem`` 目录存在、路径与命令不含 latin-1 乱码特征。文件/
    include 目录缺失只告警；编码损坏说明数据库不可信（clang-tidy 会表现为
    框架头文件大面积 file not found），此时输出明确提示并回退到内置原生
    解析器重新生成。``auto_compile_commands = false`` 时不擅自生成：损坏
    数据库被拒绝使用并明确报错。

    已有的数据库还要和工程文件/源文件比较 mtime：过期时打印显著 WARNING；
    ``auto_compile_commands = true`` 时自动重新生成，false 时只告警、不改
    数据库文件。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件，用于新鲜度比对。

    Returns:
        str | None: compile_commands.json 所在目录；不可用时为 None。
    """
    found = find_compile_commands(cfg)
    if found:
        stale_input = find_stale_database_input(cfg, found, sources)
        if stale_input is not None:
            _warn_stale_database(cfg, found, stale_input)
            if cfg["auto_compile_commands"]:
                print("[cxx-standardize] auto_compile_commands is enabled; "
                      "regenerating the compile database")
                generated = generate_compile_commands(cfg)
                if generated:
                    checked = _checked_compile_commands(cfg, generated)
                    if checked:
                        print("[cxx-standardize] compile_commands: {0}"
                              .format(checked))
                        return checked
                print("[cxx-standardize] could not regenerate the compile "
                      "database; using the existing one")
        checked = _checked_compile_commands(cfg, found)
        if checked:
            print("[cxx-standardize] compile_commands: {0}".format(checked))
            return checked
        print("[cxx-standardize] compile_commands.json unusable; continuing "
              "without it")
        return None
    if not cfg["auto_compile_commands"]:
        print("[cxx-standardize] compile_commands.json not found; continuing "
              "without it")
        return None
    generated = generate_compile_commands(cfg)
    if not generated:
        print("[cxx-standardize] continuing without compile_commands.json")
        return None
    checked = _checked_compile_commands(cfg, generated)
    if checked:
        print("[cxx-standardize] compile_commands: {0}".format(checked))
        return checked
    print("[cxx-standardize] generated compile_commands.json is unusable; "
          "continuing without it")
    return None
