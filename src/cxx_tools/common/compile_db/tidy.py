# -*- coding: utf-8 -*-
"""clang-tidy 数据库清洗与 Windows MinGW 目标参数。

clang-tidy 基于 clang，不认 GCC 的私有参数与 qmake ``precompile_header``
生成的 ``-include <TARGET>``（gcc ``.gch``）。这类内容会让整份编译命令以
clang-diagnostic-error 失败，与静态分析无关，可以剔除；清洗必须在 POSIX 与
Windows 两个平台都生效。

Windows 上还有第二类不兼容：pip 装的 clang-tidy 默认按 MSVC 目标解析标准库，
而编译数据库可能来自 MinGW/GCC。:func:`tidy_target_arguments` 是 audit 与
standardize 共用的唯一实现：只在能确定是 MinGW/GCC 编译器时补 ``--target``
（按编译器架构选 triple），能推出 MinGW 根目录时再补 ``--gcc-toolchain``。

本模块只处理条目/参数，不执行 clang-tidy。
"""

import posixpath
import re
from pathlib import Path

from .. import host
from ..process import split_args
from .constants import MINGW_I686_TARGET, MINGW_X86_64_TARGET
from .database import load_database
from .entries import entry_arguments, entry_directory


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

# clang-tidy 无法解析 TU 时输出的标记（编译错误、PCH 不兼容等）。导出与
# 判卷都据此判定"该 TU 的补丁不完整"。
TIDY_PARSE_FAILURE_MARKERS = (
    "Error while processing",
    "error: found compiler error",
    "clang-diagnostic-error",
)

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


def _same_name(left: str, right: str) -> bool:
    """按平台比较两个文件名：Windows 忽略大小写，其它平台按大小写敏感比较。

    Windows 文件系统大小写不敏感，qmake 的 TARGET 与头文件名的比较必须忽略
    大小写；POSIX 上按大小写敏感处理（macOS 的 APFS 等大小写不敏感卷没有
    单独区分），``Game`` 是真实头文件时不能被 target ``game`` 当成 PCH 引用
    剔除。D16 的后缀比较已按平台区分，这里把同一套语义用于「值基名 ==
    TARGET」的判定，避免两处口径不一致。

    Args:
        left (str): 文件名。
        right (str): 另一个文件名（通常是 qmake TARGET）。

    Returns:
        bool: 按上述平台规则相同返回 True。
    """
    if host.is_windows():
        return left.casefold() == right.casefold()
    return left == right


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

    1. 值本身以 ``.gch``/``.pch`` 结尾（clang 不能直接 include PCH 产物；
       后缀比较遵循文件系统大小写语义：Windows 不敏感、POSIX 敏感）；
    2. 同级存在 ``<值>.gch``/``<值>.pch``（覆盖 win32-g++ 的
       ``release/pch.h`` 形态，即使 pch.h 源文件真实存在也按 PCH 处理）；
    3. 值的基名与 ``target`` 相同（qmake 裸 TARGET 形态；构建目录里同名的
       可执行文件不影响判定，因此先于"真实存在即保留"判断；比较遵循本平台
       文件系统大小写语义：Windows 不敏感、POSIX 敏感）；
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
    # 1) 值本身是 PCH 产物。后缀大小写语义跟随文件系统：Windows 大小写不
    #    敏感；POSIX 敏感，``MYHEADER.PCH`` 可能是项目真实头文件，不能仅凭
    #    大写后缀就当 PCH 剔除。
    suffix_text = str(referenced)
    if host.is_windows():
        suffix_text = suffix_text.lower()
    if suffix_text.endswith(_PCH_OUTPUT_SUFFIXES):
        return True
    # 2) 同级 <值>.gch/.pch 存在：win32-g++ 的 ``-include release/pch.h``
    #    形态（pch.h 是真实源文件，PCH 产物是 pch.h.gch）。
    for suffix in _PCH_OUTPUT_SUFFIXES:
        if Path(str(referenced) + suffix).exists():
            return True
    name = referenced.name
    # 3) qmake 裸 TARGET 形态。构建目录里的可执行文件可能与 TARGET 同名，
    #    所以必须放在"真实存在即保留"之前。
    if target and _same_name(name, target):
        return True
    # 4) 真实存在的头文件/文件保留。
    if referenced.exists():
        return False
    # 5) 缺失的值：只有 PCH 常见形态才剔除，正常缺失头文件保留。
    lowered = name.lower()
    if any(hint in lowered for hint in _PCH_NAME_HINTS):
        return True
    if "." not in name:
        return not target or _same_name(name, target)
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


def clean_database_entries(entries: list, database, target: str = ""):
    """清洗数据库条目里的 GCC 私有参数与 qmake PCH 引用。

    Args:
        entries (list): compile_commands 条目列表。
        database (str | Path): 数据库路径；条目缺 ``directory`` 时按它所在目录。
        target (str): 工程目标名（qmake TARGET）。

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
                # command 字符串里的引号无法可靠重建（路径含空格时
                # " ".join 会把参数拆坏）；统一改写为 arguments 列表，
                # clang-tidy 同样接受，且参数边界不会丢失。
                copied.pop("command", None)
                copied["arguments"] = cleaned
        prepared.append(copied)
    return prepared, changed, compilers


def database_compiler(compile_dir) -> str:
    """返回编译数据库第一条命令的编译器 token（原始写法）。

    保留路径与引号：MinGW 的 target 架构（i686/i386）与根目录（``.../ucrt64``）
    要从完整 token 推断，只留基名会丢失这两类信息。无法解析时返回空串，
    调用方按"编译器未知"处理。

    Args:
        compile_dir (str | Path): compile_commands.json 所在目录。

    Returns:
        str: 编译器 token（命令首项）；数据库缺失、损坏或格式不认识时为空串。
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
        # 编译器可能带引号（路径含空格，如 "C:/Program Files/.../g++.exe"）：
        # 按平台命令行规则分词，否则引号会让编译器家族判断失效。
        parts = split_args(entry["command"])
        compiler = parts[0] if parts else ""
    else:
        compiler = ""
    if not isinstance(compiler, str):
        return ""
    return compiler


# GNU 编译器的可确认基名与版本后缀形态；启动器（ccache/distcc 等）和以
# cc/c++ 开头的普通工具（c++filt）不能按前缀当成编译器。
_GCC_COMPILER_NAMES = frozenset(("g++", "gcc", "cc", "c++"))
_GCC_COMPILER_VERSION_RE = re.compile(
    r"^(?:g\+\+|gcc|c\+\+|cc)-\d+(?:\.\d+)*$")


def is_mingw_compiler(compiler: str) -> bool:
    """判断编译命令的编译器是否属于 MinGW/GCC 家族。

    只看基名（去路径/引号/``.exe``/版本后缀），不做前缀猜测：``ccache``、
    ``c++filt`` 这类以 ``cc``/``c++`` 开头的启动器/工具不是编译器，不能因此
    在 Windows 上追加错误的 ``--target``。可确认的 GNU 家族形态：

    * 基名含 ``mingw``（``x86_64-w64-mingw32-g++``、``mingw32-make-g++``）；
    * 基名精确等于 ``g++``/``gcc``/``cc``/``c++``；
    * 带版本后缀（``g++-13``、``gcc-13.2``）；
    * 交叉工具链前缀后接 ``-g++``/``-gcc``（``aarch64-w64-mingw32-g++``）。

    Args:
        compiler (str): 编译命令首项（可能带路径/引号）。

    Returns:
        bool: 可确认属于 MinGW/GCC 家族时返回 True。
    """
    name = _compiler_basename(compiler)
    if not name:
        return False
    if "mingw" in name:
        return True
    if name in _GCC_COMPILER_NAMES:
        return True
    if _GCC_COMPILER_VERSION_RE.match(name):
        return True
    return name.endswith(("-g++", "-gcc", "-gcc-"))


def _compiler_basename(compiler) -> str:
    """取编译命令首项的可比较基名（小写、去路径/引号/``.exe``）。

    Args:
        compiler (object): 编译命令首项。

    Returns:
        str: 小写基名；空输入返回空串。
    """
    text = str(compiler or "").strip().strip('"').strip("'")
    name = text.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name


def mingw_target(compiler: str) -> str:
    """返回 clang 在 Windows 上应使用的 MinGW target triple。

    Args:
        compiler (str): 编译命令首项。

    Returns:
        str: ``x86_64-w64-windows-gnu`` 或 ``i686-w64-windows-gnu``。
    """
    lowered = str(compiler).replace("\\", "/").lower()
    if "i686" in lowered or "i386" in lowered:
        return MINGW_I686_TARGET
    return MINGW_X86_64_TARGET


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


def tidy_target_arguments(compiler: str, extra_args) -> list[str]:
    """返回 Windows 上要追加给 clang-tidy 的 MinGW 目标参数。

    audit 与 standardize 共用的唯一实现。pip 版 clang-tidy 默认按 MSVC 目标
    解析标准库；工程的编译数据库来自 MinGW 的 g++ 时，两者混用会把 MSVC
    头文件当标准库，需要补 GNU 目标。判定只认能确认属于 MinGW/GCC 家族的
    编译器：

    - 编译器是 GNU 系（g++/gcc/cc、含 ``mingw`` 或 ``-g++`` 后缀）→ 追加；
    - 编译器是 ``cl``/``clang-cl``（MSVC ABI）或 ``clang++`` 等自带目标的
      编译器 → 不追加（强加 GNU 目标会让 clang-tidy 按错误的 libstdc++ 解析）；
    - 编译器未知（数据库缺失/损坏/无编译器）→ 不猜，不追加；
    - 用户 ``tidy_extra_args`` 里已经写了 ``--target`` → 不重复追加。

    target triple 按编译器 token 的架构选择（i686/i386 → i686，其余
    x86_64）；能从 ``.../<toolchain>/bin/<compiler>`` 推出 MinGW 根目录时，
    再补 ``--gcc-toolchain``。POSIX 上恒返回空列表。

    Args:
        compiler (str): 数据库首条编译命令的编译器 token（见
            :func:`database_compiler`）；空串表示未知。
        extra_args (list[str] | None): 用户配置的额外 clang-tidy 参数。

    Returns:
        list[str]: 要追加的参数。
    """
    if not host.is_windows():
        return []
    text = str(compiler or "").strip().strip('"').strip("'")
    if not text or not is_mingw_compiler(text):
        return []
    configured = " ".join(extra_args or [])
    extra: list[str] = []
    if "--target" not in configured:
        extra.append("--extra-arg=--target=" + mingw_target(text))
    toolchain = mingw_toolchain_root(text)
    if toolchain and "--gcc-toolchain" not in configured:
        extra.append("--extra-arg=--gcc-toolchain=" + toolchain)
    return extra



# ---- clang-tidy 诊断解析与框架头不兼容建议 ----
#
# audit 与 standardize 都要在 clang-tidy 失败时判断"错误是否集中在系统/框架
# 头文件、且属于 parse/undeclared 类"，以提示 clang 版本与老框架不兼容。
# 诊断行解析、框架路径特征、项目内路径判定与建议文案只有这一份实现；两个
# 工具只在门槛（最少 error 数、框架占比）与输出形态上不同。

# clang-tidy 的带位置诊断行：``<file>:<line>:<col>: error: ...``；也接受
# 无列号的 ``<file>:<line>: error: ...``。路径从行首或空白之后的 token 开始
# 匹配（包装消息会把诊断行接在 "clang-tidy failed for <file>: " 之后），
# 路径部分不允许出现冒号（Windows 盘符单独处理），因此前缀里的冒号不会
# 被误当成路径的一部分。
_DIAGNOSTIC_RE = re.compile(
    r"(?<!\S)(?P<path>(?:[A-Za-z]:)?[^:\n]+?):(?P<line>\d+):"
    r"(?:(?P<column>\d+):)?\s*"
    r"(?P<severity>fatal error|error|warning|note):\s*(?P<message>.*)$")

# 系统/框架头文件路径特征（统一小写、反斜杠转正斜杠后判断）。覆盖 POSIX
# 系统头、Qt include、MSYS2/MinGW、MSVC/Windows SDK。
_FRAMEWORK_PATH_MARKERS = (
    "/usr/include", "/usr/local/include", "/usr/lib/gcc", "/lib/clang/",
    "/include/qt", "/qtcore/", "/qtgui/", "/qtwidgets/", "/qtnetwork/",
    "/qtqml/", "/qtquick/", "/qml/",
    "/msys64/", "/mingw64/include", "/mingw32/include",
    "/ucrt64/include", "/clang64/include",
    "/vc/tools/msvc/", "/microsoft visual studio/", "/windows kits/",
    "/microsoft sdks/",
)

# parse/undeclared 类诊断的特征子串：老框架宏（如 Qt5.6 QFlags）在新版 clang
# 两阶段名字查找下会成片报这类错误，而真正的源码逻辑错误通常不是这些形态。
# "multiple overloads"/"same signature" 是 clang>=16 解析 Qt5.6 QFlags 时
# 实际出现的 redeclaration 类错误（实测 qflags.h 两处 overload 冲突）。
_PARSE_LIKE_MARKERS = (
    "expected", "undeclared", "unknown type name", "no type named",
    "not declared", "invalid operands", "invalid use of",
    "does not name a type", "redefinition of", "no member named",
    "cannot be used", "unknown type", "multiple overloads",
    "same signature",
)

# 判定默认阈值：error 至少 2 条（实测最小 Qt5.6 工程在 qflags.h 报 2 条）、
# 框架头错误占比 >= 60%、且框架头错误中 parse/undeclared 类 >= 80% 才给出
# "版本/框架不兼容"建议，避免误判普通错误。standardize 只看单次输出，用
# ``min_errors=1``。
FRAMEWORK_ERROR_MIN = 2
FRAMEWORK_HEADER_RATIO = 0.6
PARSE_LIKE_RATIO = 0.8

_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def iter_error_diagnostics(output):
    """遍历 clang-tidy 输出里的 error/fatal error 诊断。

    Args:
        output (str): clang-tidy 进程的输出文本。

    Yields:
        re.Match: 匹配到的诊断行（含 path/severity/message 分组）。
    """
    if not isinstance(output, str):
        return
    for line in output.splitlines():
        match = _DIAGNOSTIC_RE.search(line.strip())
        if match and match.group("severity") in ("error", "fatal error"):
            yield match


def is_framework_header(path: str) -> bool:
    """判断诊断位置是否落在系统/框架头文件。

    Args:
        path (str): 诊断行的文件路径（POSIX 或 Windows 风格）。

    Returns:
        bool: 命中系统/框架头特征时返回 True。
    """
    candidate = str(path).replace("\\", "/").lower()
    return any(marker in candidate for marker in _FRAMEWORK_PATH_MARKERS)


def _normalize_mixed_path(path: str):
    """把 POSIX/Windows 混合风格的路径归一化成 POSIX 形式。

    不依赖 ``os.path.abspath``/``os.path.commonpath`` 的平台语义：POSIX 上
    这两个函数会把 ``C:\\proj\\...`` 当成相对路径拼到当前目录，导致同一份
    Windows 风格输入在 Linux 与 Windows 上判断结果不同。这里只做纯字符串
    归一化：反斜杠转正斜杠、合并 ``.``/``..``、单独保留盘符。

    Args:
        path (str): 原始路径（POSIX、Windows 或混合分隔符）。

    Returns:
        tuple[bool, str]: ``(是否绝对路径, 归一化路径)``。Windows 盘符保留为
        ``C:`` 前缀，UNC 路径保留开头的 ``//``。
    """
    text = str(path).strip().replace("\\", "/")
    match = _DRIVE_RE.match(text)
    if match:
        drive = text[:2]
        rest = text[2:]
        if not rest.startswith("/"):
            rest = "/" + rest
        return True, drive + posixpath.normpath(rest)
    if text.startswith("//"):
        # UNC 路径：posixpath.normpath 会保留开头的双斜杠。
        return True, posixpath.normpath(text)
    if text.startswith("/"):
        return True, posixpath.normpath(text)
    return False, posixpath.normpath(text)


def _is_path_prefix(candidate: str, project: str) -> bool:
    """比较两个已归一化路径的前缀关系。

    Windows 盘符路径按大小写不敏感比较（``C:/Proj`` 与 ``c:\\proj`` 相同），
    POSIX 路径按大小写敏感比较（``/Proj`` 不在 ``/proj`` 内）。

    Args:
        candidate (str): 已归一化的候选路径。
        project (str): 已归一化的项目根路径。

    Returns:
        bool: 候选路径等于项目根或位于其下时返回 True。
    """
    if not candidate or not project:
        return False
    windows = bool(_DRIVE_RE.match(candidate) or _DRIVE_RE.match(project))
    left = candidate.casefold() if windows else candidate
    right = project.casefold() if windows else project
    right = right.rstrip("/") or "/"
    return left == right or left.startswith(right.rstrip("/") + "/")


def is_inside_project(path: str, root) -> bool:
    """判断诊断路径是否在项目根目录内（与平台无关）。

    框架兼容建议只应针对项目之外的系统/框架头文件。项目自己的目录名也可能
    命中 ``/qml/`` 之类的特征（例如 ``src/qml/Generated.cpp``），必须先用
    项目根排除，否则会把项目源码错误误判成框架头不兼容。

    输入可能是 POSIX 路径、Windows 路径或混合分隔符（clang-tidy 的诊断路径
    风格随平台/驱动方式变化）；判断只做字符串归一化，因此在 POSIX 上也能
    正确识别 Windows 风格的项目内/外路径。

    Args:
        path (str): 诊断行的文件路径（POSIX 或 Windows 风格）。
        root (str | Path): 项目根目录。

    Returns:
        bool: 路径在项目内（相对路径按相对项目根处理）时返回 True。
    """
    candidate_absolute, candidate = _normalize_mixed_path(path)
    root_absolute, project = _normalize_mixed_path(str(root))
    if not root_absolute:
        if project in ("", "."):
            # 相对 root（"."/空）：相对诊断路径按项目内处理，但 ".." 逃逸
            # 视为项目外；绝对路径没有可比较的基准，保守判项目外。
            if candidate_absolute:
                return False
            return not (candidate == ".." or candidate.startswith("../"))
        if candidate_absolute:
            return False
        combined = posixpath.normpath(posixpath.join(project, candidate))
        return _is_path_prefix(combined, project)
    if not candidate_absolute:
        combined = posixpath.normpath(posixpath.join(project, candidate))
    else:
        combined = candidate
    return _is_path_prefix(combined, project)


def is_parse_like(message: str) -> bool:
    """判断诊断信息是否属于 parse/undeclared 类。

    Args:
        message (str): 诊断信息正文。

    Returns:
        bool: 属于 parse/undeclared 类时返回 True。
    """
    lowered = str(message).lower()
    return any(marker in lowered for marker in _PARSE_LIKE_MARKERS)


def framework_header_advice(outputs, root, *, min_errors=FRAMEWORK_ERROR_MIN,
                            framework_ratio=FRAMEWORK_HEADER_RATIO,
                            parse_like_ratio=PARSE_LIKE_RATIO):
    """诊断集中在框架头且为 parse/undeclared 类时给出定向建议。

    clang 版本过新时（如 clang >= 16 对 Qt 5.6 的 QFlags/Q_DECLARE_FLAGS），
    两阶段名字查找等行为变化会让老框架宏展开失败，错误位置全在 Qt/系统头
    文件里，文本看起来像项目不兼容。判定按三条门槛：

    1. error 诊断总数 >= ``min_errors``；
    2. 位于系统/框架头文件的 error 占比 >= ``framework_ratio``；
    3. 这些框架头 error 里 parse/undeclared 类占比 >= ``parse_like_ratio``。

    普通源码错误（位置在项目内、或诊断类型不是 parse/undeclared）不会命中。

    Args:
        outputs (Iterable[str]): 每段 clang-tidy 输出文本（单文件一段）。
        root (str | Path): 项目根目录；项目内的文件即使路径里含 ``/qml/``
            等框架特征也不计入框架头。
        min_errors (int): 触发建议所需的最少 error 数。
        framework_ratio (float): 框架头 error 占全部 error 的最低比例。
        parse_like_ratio (float): 框架头 error 中 parse/undeclared 类的最低比例。

    Returns:
        str | None: 定向建议；不满足判定条件时返回 None。
    """
    total = 0
    framework = 0
    parse_like = 0
    for output in outputs:
        for match in iter_error_diagnostics(output):
            total += 1
            path = match.group("path")
            if is_framework_header(path) and not is_inside_project(path, root):
                framework += 1
                if is_parse_like(match.group("message")):
                    parse_like += 1
    if total < min_errors:
        return None
    if framework / total < framework_ratio:
        return None
    if framework == 0 or parse_like / framework < parse_like_ratio:
        return None
    return (
        "疑似 clang-tidy 版本与框架头文件不兼容：{0}/{1} 条 error 诊断位于"
        "系统/框架头文件（/usr/include、Qt、MSYS2、MSVC 等），且以 "
        "parse/undeclared 类为主。This usually means the clang-tidy version "
        "is incompatible with the framework headers (e.g. clang >= 16 vs "
        "Qt 5.6 QFlags); 建议固定旧版 clang-tidy，例如 "
        "[tidy].clang_tidy = [\"clang-tidy-17\", \"clang-tidy\"] 按序探测。"
        .format(framework, total))
