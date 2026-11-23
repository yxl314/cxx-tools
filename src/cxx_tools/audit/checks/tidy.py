# -*- coding: utf-8 -*-
"""clang-tidy 检查。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import posixpath
from pathlib import Path
import re

from ...common import host
from ..build import Builder
from ..compile_db import entry_arguments
from ..config.model import Config
from ..errors import BuildError
from ...common.errors import ConfigError
from ...common.paths import display_path, ensure_dir
from ...common.process import CommandResult, run_command, which
from ..report import error_result
from ..sources import TRANSLATION_UNIT_SUFFIXES, iter_sources
from ..types import CheckResult
from ..rules import TIDY_GROUPS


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
    return checks


def tidy_header_filter(sources: list[str]) -> str:
    """根据项目源码目录生成 HeaderFilterRegex（报告与 dry-run 共用）。

    clang-tidy 的 HeaderFilterRegex 只影响头文件诊断；生成规则与项目文档
    推荐的 ``^(./|../)*(src|include)/...`` 一致，避免把第三方头文件带进来。

    Args:
        sources (list[str]): ``project.sources``。

    Returns:
        str: 头文件过滤正则；源码目录为 ``.``/空时退回 ``.*``。
    """
    if not sources or any(item in (".", "./") for item in sources):
        return ".*"
    names = []
    for item in sources:
        name = item.replace("\\", "/").strip("/")
        if not name:
            continue
        names.append(re.escape(name))
    if not names:
        return ".*"
    return r"^(\./|\.\./)*(" + "|".join(names) + r")/([^.]|\.[^./])"


def _generated_tidy_config(cfg: Config) -> tuple[dict, str]:
    """生成传给 clang-tidy 的配置和可读的 JSON 参数。

    配置完全来自 cxx_tools.audit 自己的 groups，不读取项目 .clang-tidy。使用
    ``--config`` 内联 JSON，不落盘到用户项目目录。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        tuple[dict, str]: 配置字典，以及 ``--config=`` 后的参数值。
    """
    checks = tidy_checks(cfg.tidy.groups)
    config = {
        "Checks": ",".join(checks),
        "HeaderFilterRegex": tidy_header_filter(cfg.project.sources),
        "SystemHeaders": False,
    }
    return config, json.dumps(config, ensure_ascii=False,
                              separators=(",", ":"))


def resolve_clang_tidy(cfg: Config) -> str:
    """按 ``[tidy].clang_tidy`` 候选顺序探测 clang-tidy。

    候选来自配置解析：字符串配置是单元素列表，数组配置按书写顺序探测。
    预检（registry）和运行期（:func:`run_tidy`）共用这一份解析，避免
    "预检说能找到、运行时说找不到"。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        str: ``shutil.which`` 解析到的第一个可用可执行文件路径。

    Raises:
        ConfigError: 所有候选都不在 PATH 中；错误信息列出已试候选。
    """
    tried: list[str] = []
    for candidate in cfg.tidy.clang_tidy:
        found = which(candidate)
        if found is not None:
            return found
        tried.append(candidate)
    raise ConfigError(
        "clang-tidy not found; checked candidates: {0}"
        "（可写版本化命令名如 clang-tidy-17，或在 [tidy].clang_tidy 用数组"
        "按序探测）".format(", ".join(tried) or "（空列表）"))


# clang-tidy 的带位置诊断行：``<file>:<line>:<col>: error: ...``；也接受
# 无列号的 ``<file>:<line>: error: ...``。只统计 error/fatal error：warning
# 与 note 不算，避免把普通告警误判成框架兼容性问题。
_DIAGNOSTIC_RE = re.compile(
    r"^(?P<path>.+?):(?P<line>\d+):(?:(?P<column>\d+):)?\s*"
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

# 判定阈值：error 至少 2 条（实测最小 Qt5.6 工程在 qflags.h 报 2 条）、
# 框架头错误占比 >= 60%、且框架头错误中 parse/undeclared 类 >= 80% 才给出
# "版本/框架不兼容"建议，避免误判普通错误。
_FRAMEWORK_ERROR_MIN = 2
_FRAMEWORK_HEADER_RATIO = 0.6
_PARSE_LIKE_RATIO = 0.8


def _iter_error_diagnostics(output: str):
    """遍历 clang-tidy 输出里的 error/fatal error 诊断。

    Args:
        output (str): 单个 clang-tidy 进程的输出文本。

    Yields:
        re.Match: 匹配到的诊断行（含 path/severity/message 分组）。
    """
    for line in output.splitlines():
        match = _DIAGNOSTIC_RE.match(line.strip())
        if match and match.group("severity") in ("error", "fatal error"):
            yield match


def _is_framework_header(path: str) -> bool:
    """判断诊断位置是否落在系统/框架头文件。

    Args:
        path (str): 诊断行的文件路径（POSIX 或 Windows 风格）。

    Returns:
        bool: 命中系统/框架头特征时返回 True。
    """
    candidate = path.replace("\\", "/").lower()
    return any(marker in candidate for marker in _FRAMEWORK_PATH_MARKERS)


_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _normalize_mixed_path(path: str) -> tuple[bool, str]:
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


def _same_path_prefix(candidate: str, project: str) -> bool:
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


def _is_inside_project(path: str, root: Path) -> bool:
    """判断诊断路径是否在项目根目录内（与平台无关）。

    框架兼容建议只应针对项目之外的系统/框架头文件。项目自己的目录名也可能
    命中 ``/qml/`` 之类的特征（例如 ``src/qml/Generated.cpp``），必须先用
    项目根排除，否则会把项目源码错误误判成框架头不兼容。

    输入可能是 POSIX 路径、Windows 路径或混合分隔符（clang-tidy 的诊断路径
    风格随平台/驱动方式变化）；判断只做字符串归一化，因此在 POSIX 上也能
    正确识别 Windows 风格的项目内/外路径。

    Args:
        path (str): 诊断行的文件路径（POSIX 或 Windows 风格）。
        root (Path): 项目根目录。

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
        return _same_path_prefix(combined, project)
    if not candidate_absolute:
        combined = posixpath.normpath(posixpath.join(project, candidate))
    else:
        combined = candidate
    return _same_path_prefix(combined, project)


def _is_parse_like(message: str) -> bool:
    """判断诊断信息是否属于 parse/undeclared 类。

    Args:
        message (str): 诊断信息正文。

    Returns:
        bool: 属于 parse/undeclared 类时返回 True。
    """
    lowered = message.lower()
    return any(marker in lowered for marker in _PARSE_LIKE_MARKERS)


def framework_compat_advice(
        outputs: list[tuple[Path, CommandResult]],
        root: Path | None = None) -> str | None:
    """诊断集中在框架头且为 parse/undeclared 类时给出定向建议。

    clang 版本过新时（如 clang >= 16 对 Qt 5.6 的 QFlags/Q_DECLARE_FLAGS），
    两阶段名字查找等行为变化会让老框架宏展开失败，错误位置全在 Qt/系统头
    文件里，文本看起来像项目不兼容。这里按三条门槛识别：

    1. error 诊断总数 >= :data:`_FRAMEWORK_ERROR_MIN`；
    2. 位于系统/框架头文件的 error 占比 >= :data:`_FRAMEWORK_HEADER_RATIO`；
    3. 这些框架头 error 里 parse/undeclared 类占比 >= :data:`_PARSE_LIKE_RATIO`。

    普通源码错误（位置在项目内、或诊断类型不是 parse/undeclared）不会命中。

    Args:
        outputs (list[tuple[Path, CommandResult]]): 每个文件的 clang-tidy 结果。
        root (Path | None): 项目根目录；给出时，项目内的文件即使路径里含
            ``/qml/`` 等框架特征也不计入框架头（避免把项目源码错误误判成
            框架版本不兼容）。None 表示只按路径特征判断（兼容旧调用）。

    Returns:
        str | None: 定向建议；不满足判定条件时返回 None。
    """
    total = 0
    framework = 0
    parse_like = 0
    for _path, result in outputs:
        for match in _iter_error_diagnostics(result.output or ""):
            total += 1
            path = match.group("path")
            if _is_framework_header(path) and (
                    root is None or not _is_inside_project(path, root)):
                framework += 1
                if _is_parse_like(match.group("message")):
                    parse_like += 1
    if total < _FRAMEWORK_ERROR_MIN:
        return None
    if framework / total < _FRAMEWORK_HEADER_RATIO:
        return None
    if framework == 0 or parse_like / framework < _PARSE_LIKE_RATIO:
        return None
    return (
        "疑似 clang-tidy 版本与框架头文件不兼容：{0}/{1} 条 error 诊断位于"
        "系统/框架头文件（/usr/include、Qt、MSYS2、MSVC 等），且以 "
        "parse/undeclared 类为主。建议固定旧版 clang-tidy（已知 clang>=16 "
        "与 Qt 5.6 的 QFlags/Q_DECLARE_FLAGS 不兼容），例如 "
        "[tidy].clang_tidy = [\"clang-tidy-17\", \"clang-tidy\"] 按序探测。"
        .format(framework, total))


def _compile_db_files(compile_db: Path) -> set[Path] | None:
    """返回 compile_commands.json 中登记过的源文件集合。

    Args:
        compile_db (Path): compile_commands.json 路径。

    Returns:
        set[Path] | None: 绝对路径集合；数据库无法读取/解析时返回 None（不启用过滤）。
    """
    try:
        entries = json.loads(compile_db.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(entries, list):
        return None
    files: set[Path] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw = entry.get("file")
        if not raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            directory = entry.get("directory")
            if not directory:
                continue
            path = Path(directory) / path
        try:
            files.add(path.resolve())
        except OSError:
            files.add(path)
    return files


# clang-tidy 基于 clang，不认 MinGW GCC 的私有参数；Windows 上 qmake 的
# win32-g++ mkspec 会生成这些参数，clang-tidy 一旦遇到就以
# clang-diagnostic-error 拒绝整份编译命令。它们与静态分析无关，可以剔除。
# POSIX 上也可能出现同类参数（qmake/gcc 工程），清洗因此不再按平台分流。
_GCC_ONLY_ARGUMENTS = ("-fno-keep-inline-dllexport", "-mthreads")
_GCC_ONLY_PREFIXES = ("-Wa,",)

# qmake 的 gcc PCH 产物后缀；clang 不能直接 -include 它们。
_PCH_OUTPUT_SUFFIXES = (".gch", ".pch")

# 缺失文件的基名里出现这些预编译头常见标记时按 PCH 引用剔除。
_PCH_NAME_HINTS = ("pch", "precompiled", "precomp", "stdafx")


def _is_gcc_only(argument: str) -> bool:
    """判断参数是否只对 MinGW GCC 有意义。

    Args:
        argument (str): 编译命令里的一个参数。

    Returns:
        bool: 需要从 clang-tidy 数据库里剔除时返回 True。
    """
    return (argument in _GCC_ONLY_ARGUMENTS
            or any(argument.startswith(prefix)
                   for prefix in _GCC_ONLY_PREFIXES))


def _is_pch_include(value: str, target: str, directory: Path) -> bool:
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
    3. 值的基名与 ``project.target`` 相同（qmake 裸 TARGET 形态；构建目录里
       同名的可执行文件不影响判定，因此先于"真实存在即保留"判断）；
    4. 值真实存在且没有 PCH 产物 → 保留（真实头文件）；
    5. 值不存在时，基名含 pch/预编译头常见名、或基名无扩展名且形如 TARGET
       （未配置 target 时放宽为任意无扩展名裸名）才剔除；缺失但看起来正常
       的头文件（``extra.h``）保留。

    Args:
        value (str): ``-include`` 后面的参数值。
        target (str): ``project.target``；空串表示未配置。
        directory (Path): 编译命令的工作目录（相对路径按它解析）。

    Returns:
        bool: 该 ``-include`` 是 PCH 引用、应从数据库剔除时返回 True。
    """
    text = value.strip().strip('"').strip("'")
    if not text or text.startswith("-"):
        return False
    referenced = Path(text)
    if not referenced.is_absolute():
        referenced = directory / referenced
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


def _entry_directory(entry: dict, compile_db: Path) -> Path:
    """返回编译数据库条目的工作目录。

    Args:
        entry (dict): compile_commands.json 的单条记录。
        compile_db (Path): 数据库路径；条目没有 ``directory`` 时按它所在目录。

    Returns:
        Path: 解析后的工作目录。
    """
    raw = entry.get("directory")
    if isinstance(raw, str) and raw.strip():
        path = Path(raw)
        try:
            return path.resolve()
        except OSError:
            return path
    return compile_db.parent


def _clean_arguments(arguments: list[str], target: str,
                     directory: Path) -> list[str]:
    """剔除 clang-tidy 无法消费的 GCC 参数与 qmake PCH 引用。

    Args:
        arguments (list[str]): 编译命令参数列表。
        target (str): ``project.target``。
        directory (Path): 编译命令工作目录（相对路径按它解析）。

    Returns:
        list[str]: 清洗后的参数列表；没有变化时内容与输入一致。
    """
    cleaned: list[str] = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if (argument == "-include" and index + 1 < len(arguments)
                and _is_pch_include(arguments[index + 1], target, directory)):
            index += 2
            continue
        if _is_gcc_only(argument):
            index += 1
            continue
        cleaned.append(argument)
        index += 1
    return cleaned


def _is_mingw_compiler(compiler: str) -> bool:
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


def _mingw_target(compiler: str) -> str:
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


def _mingw_toolchain_root(compiler: str) -> str | None:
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


def _prepare_tidy_compile_db(
        compile_db: Path, extra_args: list[str],
        cfg: Config) -> tuple[Path, list[str], list[str]]:
    """为 clang-tidy 清洗编译数据库，并准备平台兼容的额外参数。

    qmake/gcc 工程生成的编译数据库不能原样交给 clang-tidy：

    1. **PCH 引用**：``precompile_header`` 会给每条命令追加
       ``-include <TARGET>``（POSIX qmake）或 ``-include release/pch.h``
       （Windows win32-g++，同级有 ``pch.h.gch``）；clang 不认 gcc 的
       ``.gch`` 机制，会对每个文件报 file not found。判定保守（见
       :func:`_is_pch_include`），真实存在的头文件不会被删除。POSIX 与
       Windows 都要清洗。
    2. **GCC 私有参数**：``-mthreads``、``-Wa,...`` 等 clang 不认识的参数会让
       clang-tidy 直接拒绝整份编译命令；原实现只在 Windows 上剔除，现在同样
       不再按平台分流。
    3. **MinGW target**（仅 Windows）：clang-tidy 默认 target 是 MSVC ABI，
       而 qmake 工程用 MinGW libstdc++；从数据库检测 MinGW/GCC 编译器后追加
       ``--target``（能推出 MinGW 根时再追加 ``--gcc-toolchain``）。用户
       ``[tidy] extra_args`` 里已显式给出的参数不重复追加。

    清洗后的数据库写到 ``<数据库目录>/clang-tidy-db/compile_commands.json``，
    原始文件不动；没有需要清洗的条目时直接返回原数据库（POSIX 上无副作用）。

    Args:
        compile_db (Path): 原始 compile_commands.json。
        extra_args (list[str]): 用户配置的 clang-tidy 额外参数。
        cfg (Config): 完整配置对象（读取 ``project.target``）。

    Returns:
        tuple[Path, list[str], list[str]]: 实际使用的数据库、自动追加的
        clang-tidy 参数，以及写入报告的可读提示。
    """
    notes: list[str] = []
    try:
        entries = json.loads(compile_db.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return compile_db, [], notes
    if not isinstance(entries, list):
        return compile_db, [], notes

    target = cfg.project.target
    compilers: list[str] = []
    prepared = []
    changed = False
    for entry in entries:
        if not isinstance(entry, dict):
            prepared.append(entry)
            continue
        copied = dict(entry)
        arguments = entry_arguments(copied)
        if arguments:
            compilers.append(arguments[0])
            directory = _entry_directory(copied, compile_db)
            cleaned = _clean_arguments(arguments, target, directory)
            if cleaned != arguments:
                changed = True
                if isinstance(copied.get("arguments"), list):
                    copied["arguments"] = cleaned
                else:
                    # command 字符串里的引号无法可靠重建（路径含空格时
                    # " ".join 会把参数拆坏）；统一改写为 arguments 列表，
                    # clang-tidy 同样接受，且参数边界不会丢失。
                    copied["arguments"] = cleaned
                    copied.pop("command", None)
        prepared.append(copied)

    mingw = None
    if host.is_windows():
        mingw = next((item for item in compilers if _is_mingw_compiler(item)),
                     None)
    extra: list[str] = []
    if mingw is not None:
        user_text = " ".join(extra_args)
        if "--target" not in user_text:
            extra.append("--extra-arg=--target=" + _mingw_target(mingw))
        toolchain = _mingw_toolchain_root(mingw)
        if toolchain and "--gcc-toolchain" not in user_text:
            extra.append("--extra-arg=--gcc-toolchain=" + toolchain)

    if not changed and mingw is None:
        return compile_db, extra, notes

    target_dir = compile_db.parent / "clang-tidy-db"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        prepared_path = target_dir / "compile_commands.json"
        prepared_path.write_text(
            json.dumps(prepared, ensure_ascii=False, indent=2),
            encoding="utf-8")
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


def run_tidy(cfg: Config) -> CheckResult:
    """按 cxx_tools.audit 的组开关生成配置并运行 clang-tidy。

    不读取、不修改项目根目录的 .clang-tidy；检查集合来自
    ``cfg.tidy.groups``，通过 ``--config`` 内联传给 clang-tidy。项目和
    cxx_tools.ci 的 tidy 文件因此不会影响审计结果。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；工具缺失、命令失败或诊断超阈值时失败。
    """
    report = cfg.tidy.report
    ensure_dir(report.parent)
    if not any(cfg.tidy.groups.values()):
        # 显式强制运行一个被禁用且没有打开任何组的 tidy 时，不能让
        # clang-tidy 在空检查集上静默通过。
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
    # 把统计数虚高（实测 Qt CoreLib 291 个源文件里 81 个属于这类，unique 发现
    # 从 9084 虚高到 13625）。
    skipped_files = 0
    db_files = _compile_db_files(compile_db)
    if db_files is not None:
        selected: list[Path] = []
        for path in files:
            try:
                resolved = path.resolve()
            except OSError:
                resolved = path
            if resolved in db_files:
                selected.append(path)
            else:
                skipped_files += 1
        if not selected:
            return error_result(
                report, "tidy", "clang-tidy",
                f"compile_commands 中没有可审计的 TU（{len(files)} 个源文件均无编译命令）")
        files = selected

    compile_db, mingw_args, prepare_notes = _prepare_tidy_compile_db(
        compile_db, cfg.tidy.extra_args, cfg)
    db_notes.extend(prepare_notes)
    generated, config_arg = _generated_tidy_config(cfg)
    base = [
        # 用 PATH 解析后的实际路径，而不是配置里的裸命令名：Windows 的
        # CreateProcess 不按 PATHEXT 解析 .bat/.cmd 包装（npm 安装的
        # clang-tidy 就是这种），裸名可能被解析到同名的其它可执行文件上。
        # 候选列表已在上面按序探测，这里直接用第一个可用的路径。
        clang_tidy,
        "-p", str(compile_db.parent),
        "--quiet",
        "--config=" + config_arg,
    ]
    base.extend(mingw_args)
    base.extend(cfg.tidy.extra_args)

    def _one(path: Path) -> tuple[Path, CommandResult]:
        """执行单个文件的 clang-tidy 检查。"""
        cmd = base + [str(path)]
        return path, run_command(cmd, cwd=cfg.project.root)

    outputs: list[tuple[Path, CommandResult]] = []
    with ThreadPoolExecutor(max_workers=cfg.tidy.jobs) as pool:
        futures = [pool.submit(_one, p) for p in files]
        for fut in as_completed(futures):
            outputs.append(fut.result())

    groups = [name for name, enabled in cfg.tidy.groups.items() if enabled]
    # 版本/框架不兼容的定向建议：只有错误集中在系统/框架头且属于
    # parse/undeclared 类才给出，普通源码错误不会命中。
    advice = framework_compat_advice(outputs, cfg.project.root)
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
            fh.write(f"## {display_path(path, cfg.project.root)}  [exit={result.returncode}]\n")
            fh.write((result.output or "（无诊断）") + "\n\n")

    errors = 0
    warnings = 0
    failed_commands = 0
    for _, result in outputs:
        if not result.ok:
            failed_commands += 1
        for line in result.output.splitlines():
            if "error:" in line:
                errors += 1
            elif "warning:" in line:
                warnings += 1

    diagnostics_ok = errors == 0 and (warnings == 0 or not cfg.tidy.fail_on_warnings)
    ok = bool(outputs) and failed_commands == 0 and diagnostics_ok
    summary = f"{len(files)} 个文件，{errors} 个错误，{warnings} 个警告"
    if skipped_files:
        summary += f"，跳过 {skipped_files} 个无编译命令的文件"
    if failed_commands:
        summary += f"，{failed_commands} 条命令失败"
    if any(note.startswith("WARNING") for note in db_notes):
        summary += "，编译数据库 WARNING（详见报告）"
    if advice:
        summary += "，疑似 clang 版本/框架不兼容（建议见报告）"
    details = list(db_notes)
    if advice:
        details.append("建议: " + advice)
    return CheckResult("tidy", report, ok, summary,
                       details="\n".join(details))
