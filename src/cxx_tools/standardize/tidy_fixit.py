# -*- coding: utf-8 -*-
"""clang-tidy 调用，以及用 clang 官方工具把它的 fixit 应用到源码。

tidy 修复可能**跨文件**：一条命名诊断的 fixit 同时包含头文件里的声明与各
TU 里的使用点。只应用当前文件那半边会造出"声明改了、使用点没改"（或
反过来）的半截工程——``--apply`` 退出 0 但工程编译失败（二轮 H2S-02）。
因此 standardize 的 tidy 阶段分两步：

1. 导出：每个文件单独跑 clang-tidy（``--export-fixes``），只读导出、不落盘；
2. 合并：把全部 TU 的 fix YAML 交给 clang-apply-replacements，对所有目标
   文件的临时副本做一次全局合并（冲突由官方工具检测），再把结果放进
   暂存区。目标文件里任一替换落在项目外、构建/暂存目录、配置排除范围或
   不存在的路径时，**整条诊断组一起丢弃**并告警：宁可少改，不可半改。

``tidy_file`` 是单文件库入口（不经全局合并）：它同样按"诊断组"过滤，跨
文件组整组丢弃，保证单独调用也不会写出半截结果。
"""

import os
import re
import shutil
import tempfile
from pathlib import Path

from cxx_tools.common import host
from cxx_tools.common.compile_db.constants import DB_FILENAME
from cxx_tools.common.compile_db.database import (database_path,
                                                  load_database)
from cxx_tools.common.compile_db.entries import entry_directory
from cxx_tools.common.compile_db.tidy import (TIDY_PARSE_FAILURE_MARKERS,
                                              database_compiler,
                                              tidy_target_arguments)
from cxx_tools.common.exit_codes import (EXIT_CANNOT_EXECUTE,
                                         EXIT_COMMAND_MISSING, EXIT_TIMEOUT)
from cxx_tools.common.paths import is_within, is_within_real
from cxx_tools.common.process import run_command
from cxx_tools.common.tools import require_tool_candidates

from . import discover, pathkey
from .errors import StandardizeError
from .yaml_scalar import decode_scalar, decode_scalar_with_quote


# 官方合并工具的名字：通常与 clang-tidy 同目录，版本后缀也一致。
_APPLY_TOOL_NAME = "clang-apply-replacements"

# clang-tidy 导出的 fix YAML：诊断位置与每条 replacement 的 FilePath。
# 这里只定位 FilePath 标量并改写到暂存副本，不解析 offset/length/文本，
# 合并、冲突检测与落盘全部交给 clang-apply-replacements。
_FIX_PATH_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<item>-[ \t]+)?FilePath:[ \t]*"
    r"(?P<quote>['\"]?)(?P<value>.*?)(?P=quote)[ \t]*$")

# 诊断列表项、普通 key 行、MainSourceFile 行：用于确定"哪些行属于同一条
# 诊断的 Replacements 段"。clang-tidy 的 YAML 由 llvm::yaml 生成，缩进稳定。
_DIAGNOSTIC_RE = re.compile(r"^(?P<indent>[ \t]*)-[ \t]+DiagnosticName:")
_KEY_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<key>[A-Za-z_][A-Za-z0-9_-]*):(?P<value>.*)$")
_MAIN_SOURCE_RE = re.compile(r"^MainSourceFile:[ \t]*(?P<value>.*?)[ \t]*$")

# 单文件入口把"不属于当前文件"的路径改写成这个不存在的占位路径：
# clang-apply-replacements 会打印 "doesn't exist. Ignoring..." 并跳过。
_PLACEHOLDER_NAME = "not-the-current-file"


def _apply_tool_candidates(tidy_executable):
    """返回 clang-apply-replacements 的探测顺序。

    clang 官方工具通常与 clang-tidy 装在同一目录，版本化命令名也对应
    （clang-tidy-17 对应 clang-apply-replacements-17）。先按 clang-tidy 的
    目录和命名推导，再退回 PATH 里的通用名字。

    Args:
        tidy_executable (str): 已解析的 clang-tidy 可执行文件路径。

    Returns:
        list[str]: 候选命令，按优先级排列。
    """
    candidates = []
    name = os.path.basename(tidy_executable)
    if "clang-tidy" in name:
        candidates.append(os.path.join(
            os.path.dirname(os.path.abspath(tidy_executable)),
            name.replace("clang-tidy", _APPLY_TOOL_NAME)))
    candidates.append(_APPLY_TOOL_NAME)
    return candidates


def resolve_apply_replacements(tidy_executable):
    """探测 clang-apply-replacements，返回可执行文件路径。

    Args:
        tidy_executable (str): 已解析的 clang-tidy 可执行文件路径。

    Returns:
        str: ``shutil.which`` 解析到的可执行文件路径。

    Raises:
        StandardizeError: 所有候选都不存在。
    """
    candidates = _apply_tool_candidates(tidy_executable)
    return require_tool_candidates(
        candidates, _APPLY_TOOL_NAME, StandardizeError,
        hint="; install clang-tools and put it next to clang-tidy or on PATH")


def _normalized_fix_path(value):
    """把路径归一化成可比较的形式。

    FilePath 可能用正斜杠或反斜杠书写；Windows 比较不区分大小写（normcase
    只在 Windows 上折叠大小写）。POSIX 上保持大小写敏感。

    Args:
        value (str): 路径文本。

    Returns:
        str: 归一化后的路径。
    """
    return os.path.normcase(value.replace("\\", "/"))


def _fix_path_forms(path, bases):
    """返回当前文件在 fix YAML 里可能出现的路径写法（归一化后）。

    clang-tidy 的 FilePath 可能是绝对路径、相对某个基准目录的路径，或符号
    链接解析后的真实路径。这里列出同一文件的各种候选写法，用于在 YAML 文本
    里识别“这条 fix 属于当前文件”，不需要解析 YAML 标量。

    Args:
        path (str): 当前文件绝对路径。
        bases (list[str]): 相对路径的解析基准目录，按优先级排列。

    Returns:
        frozenset[str]: 归一化后的路径字符串集合。
    """
    absolute = os.path.abspath(path)
    real = os.path.realpath(absolute)
    values = {absolute, real}
    for base in bases:
        values.add(os.path.relpath(absolute, base))
        values.add(os.path.relpath(real, base))
    return frozenset(_normalized_fix_path(value) for value in values)


def _decode_fix_path(quote, value):
    """去掉 YAML 标量的引号，得到 fix 里的路径文本。

    解码规则与改名导出共用同一份实现（见 ``yaml_scalar``）：clang-tidy 的
    路径几乎总是单引号标量（单引号内只有 ``''`` 需要还原）；含引号或非
    ASCII 字符（中文目录）时是双引号标量，反斜杠在双引号里会被转义，这里
    只还原反斜杠和双引号两种情况。路径里出现其它转义时当作"不是当前文件"
    处理，宁可跳过该条 fix，也不会把源码路径改错。

    Args:
        quote (str): 标量引号字符；无引号时为空字符串。
        value (str): 标量内容。

    Returns:
        str: 去掉引号、还原常见转义后的路径文本。
    """
    return decode_scalar_with_quote(quote, value)


def _decode_scalar(value):
    """解析 YAML 标量：自动识别单/双引号并还原转义。

    Args:
        value (str): 原始标量文本（可能带引号）。

    Returns:
        str: 去引号、还原转义后的文本。
    """
    return decode_scalar(value)


def parse_fix_yaml(text):
    """解析 clang-tidy 导出的 fix YAML，按诊断（diagnostic）分组。

    只提取"每条诊断的 Replacements 里有哪些目标文件"，不解析 offset/
    length/替换文本——真正合并交给 clang-apply-replacements。分组是必需的：
    一条诊断的替换必须整组保留或整组丢弃，否则就会出现半截修复。

    Args:
        text (str): 单个 fix YAML 的内容。

    Returns:
        tuple[str, list[list[tuple[int, str, str]]]]: ``(MainSourceFile,
        诊断组列表)``；每个组是 ``(行号, 行前缀, 目标路径文本)`` 列表。
        没有 Replacements 的诊断不会出现在结果里。
    """
    main_source = ""
    groups = []
    group = None
    in_replacements = False
    replacements_indent = None
    block_indent = None
    for index, line in enumerate(text.splitlines(True)):
        body = line.rstrip("\r\n")
        indent = len(body) - len(body.lstrip(" \t"))
        if block_indent is not None:
            if body.strip() and indent <= block_indent:
                # 块标量结束，这一行按普通 YAML 继续处理。
                block_indent = None
            else:
                continue
        match = _MAIN_SOURCE_RE.match(body)
        if match is not None:
            main_source = _decode_scalar(match.group("value"))
            continue
        match = _DIAGNOSTIC_RE.match(body)
        if match is not None:
            group = []
            groups.append(group)
            in_replacements = False
            replacements_indent = None
            continue
        if body.lstrip().startswith("-"):
            if in_replacements and group is not None:
                match = _FIX_PATH_LINE_RE.match(body)
                if match is not None:
                    value = _decode_fix_path(
                        match.group("quote"), match.group("value"))
                    if value:
                        prefix = (match.group("indent")
                                  + (match.group("item") or ""))
                        group.append((index, prefix, value))
            continue
        match = _KEY_LINE_RE.match(body)
        if match is None:
            continue
        key = match.group("key")
        if key == "Replacements":
            in_replacements = True
            replacements_indent = indent
            continue
        if in_replacements and indent <= (replacements_indent or 0):
            in_replacements = False
        if key == "ReplacementText":
            value = match.group("value").strip()
            if value[:1] in ("|", ">"):
                block_indent = indent
    return main_source, [item for item in groups if item]


def _rewrite_fix_yaml(text, targets, placeholder):
    """按行改写 fix YAML 里的 replacement FilePath。

    Args:
        text (str): fix YAML 内容。
        targets (dict[int, str]): 行号到新路径的映射；未出现在映射里的行
            原样保留。
        placeholder (str): 指向不存在文件的占位路径。

    Returns:
        str: 改写后的 YAML 内容。
    """
    output = []
    for index, line in enumerate(text.splitlines(True)):
        target = targets.get(index)
        if target is None:
            output.append(line)
            continue
        body = line.rstrip("\r\n")
        newline = line[len(body):]
        match = _FIX_PATH_LINE_RE.match(body)
        if match is None:
            output.append(line)
            continue
        prefix = match.group("indent") + (match.group("item") or "")
        output.append("{0}FilePath: '{1}'{2}".format(
            prefix, target.replace("'", "''"), newline))
    return "".join(output)


def _rewrite_fix_paths(text, forms, staged, ignored):
    """把 fix YAML 里的 FilePath 改写到暂存副本或占位路径（单文件入口）。

    属于当前文件的路径改指暂存副本；其它路径（被 include 的项目头文件、
    Qt/系统头文件）统一改指一个不存在的占位路径，clang-apply-replacements
    会跳过它们。**整条诊断组一起丢弃**：只要一条诊断的任一替换落在别处，
    就把该组所有 FilePath 改成占位路径，避免"声明没改、引用改了"的半截
    修复（H2S-02）。

    Args:
        text (str): 单个 clang-tidy fix YAML 的内容。
        forms (frozenset[str]): :func:`_fix_path_forms` 的结果。
        staged (str): 当前文件暂存副本路径。
        ignored (str): 不存在的占位路径。

    Returns:
        tuple[str, int]: 改写后的 YAML 内容与被整组丢弃的诊断组数。
    """
    _main, groups = parse_fix_yaml(text)
    targets = {}
    dropped = 0
    for group in groups:
        keep = all(_normalized_fix_path(value) in forms
                   for _index, _prefix, value in group)
        if not keep:
            dropped += 1
        for index, _prefix, _value in group:
            targets[index] = staged if keep else ignored
    return _rewrite_fix_yaml(text, targets, ignored), dropped


def _exported_fix_files(fixes_dir):
    """返回 clang-tidy 导出的 fix YAML 文件。

    导出文件统一落在 fixes 目录里，随后整个目录交给
    clang-apply-replacements；没有修复时该目录为空。

    Args:
        fixes_dir (str): 导出目录。

    Returns:
        list[str]: 按文件名排序的 YAML 文件路径。
    """
    if not os.path.isdir(fixes_dir):
        return []
    return [os.path.join(fixes_dir, name)
            for name in sorted(os.listdir(fixes_dir))
            if name.endswith(".yaml")
            and os.path.isfile(os.path.join(fixes_dir, name))]


def is_real_failure(result):
    """判断 clang-tidy 这次执行是否算失败。

    不能只看返回码：项目 ``.clang-tidy`` 开 ``WarningsAsErrors`` 时，普通
    告警也会让 clang-tidy 返回非零，但 ``--export-fixes`` 导出的补丁仍然
    有效。只有超时、无法执行、或输出里带 TU 解析失败标记时才不能继续。
    改名导出（``rename/export.py``）与普通 tidy 阶段共用这一份判定，避免
    两个入口对同一配置得出相反结论。

    Args:
        result (cxx_tools.common.process.CommandResult): 执行结果。

    Returns:
        bool: 需要终止流水线时返回 True。
    """
    if result.returncode in (EXIT_TIMEOUT, EXIT_CANNOT_EXECUTE,
                             EXIT_COMMAND_MISSING):
        return True
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    return any(marker in output for marker in TIDY_PARSE_FAILURE_MARKERS)


def _run_tidy_export(cfg, path, compile_dir, fixes_dir):
    """运行 clang-tidy 把 fixit 导出到 fixes_dir（不落盘）。

    ``--header-filter=.*`` 是跨文件一致性的前提：默认 header-filter 会抑制
    TU 里项目头文件的诊断，导致头文件声明被 TU 使用点"看见"之前就没有
    fixit，命名修复只能改一半（H2S-02 场景 A）。合并阶段按项目根/排除范围
    过滤目标文件，所以这里粗放行不会改写工程外文件；用户显式放在
    ``tidy_extra_args`` 里的 ``--header-filter`` 仍可覆盖本参数。

    非零返回码本身不算失败（``WarningsAsErrors`` 下告警也会返回非零），
    判定口径见 :func:`is_real_failure`。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        compile_dir (str | None): compile_commands.json 所在目录。
        fixes_dir (str): 导出目录（必须已存在）。

    Raises:
        StandardizeError: clang-tidy 不可用、超时或 TU 解析失败。
    """
    executable = cfg["clang_tidy_path"]
    export_file = os.path.join(fixes_dir, "fixes.yaml")
    command = [executable, "--quiet", "--export-fixes=" + export_file]
    tidy_config = cfg.get("clang_tidy_config")
    if tidy_config:
        # 显式 --config-file 优先于 .clang-tidy 的就近查找；我们没有
        # 传 inline --config，两者不会冲突。
        command.append("--config-file=" + tidy_config)
    if compile_dir:
        command.extend(["-p", compile_dir])
    else:
        # 没有可用数据库时给一个空目录：否则 clang-tidy 会从源码目录
        # 自行发现一份被 standardize 拒绝的 compile_commands.json，
        # “continuing without it”就成了假话。
        empty_db = os.path.join(os.path.dirname(fixes_dir), "no-compile-db")
        os.makedirs(empty_db, exist_ok=True)
        command.extend(["-p", empty_db])
    # Windows + MinGW 编译数据库：补 --target，让 pip 版 clang-tidy 不按
    # MSVC 目标解析标准库。编译器从数据库首条命令读取；只有确认是
    # MinGW/GCC 家族才追加（audit 与 standardize 共用同一实现）。这里先按
    # 平台短路，避免 POSIX 上每个文件都重复解析整个编译数据库。
    if host.is_windows():
        command.extend(tidy_target_arguments(
            database_compiler(compile_dir), cfg.get("tidy_extra_args")))
    command.append("--header-filter=.*")
    command.extend(cfg.get("tidy_extra_args") or [])
    command.append(path)
    result = run_command(command, cfg["root"])
    if is_real_failure(result):
        output = ((result.stderr or "").strip()
                  or (result.stdout or "").strip())
        raise StandardizeError(
            "clang-tidy failed for {0}: {1}".format(
                path, output or "exit code {0}".format(result.returncode)))


def export_fix_yaml(cfg, path, compile_dir):
    """运行 clang-tidy 并返回它导出的 fix YAML 文本列表。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        compile_dir (str | None): compile_commands.json 所在目录。

    Returns:
        list[str]: fix YAML 文本；没有修复时为空列表。

    Raises:
        StandardizeError: clang-tidy 不可用或执行失败。
    """
    work_dir = tempfile.mkdtemp(prefix="standardize-tidy-")
    try:
        fixes_dir = os.path.join(work_dir, "export")
        os.makedirs(fixes_dir)
        # clang-tidy 的 --export-fixes 只接受文件（传目录会报 “Is a directory”），
        # 所以先落成 fixes 目录里的一个 YAML。
        _run_tidy_export(cfg, path, compile_dir, fixes_dir)
        fix_files = _exported_fix_files(fixes_dir)
        result = []
        for fix_file in fix_files:
            with open(fix_file, "r", encoding="utf-8",
                      errors="replace") as stream:
                result.append(stream.read())
        return result
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _apply_current_file_only(cfg, path, yamls, compile_dir):
    """单文件入口：只应用当前文件的替换，跨文件诊断组整组丢弃。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        yamls (list[str]): :func:`export_fix_yaml` 的结果。
        compile_dir (str | None): compile_commands.json 所在目录。

    Returns:
        bytes: 应用单文件修复后的 UTF-8 内容。

    Raises:
        StandardizeError: clang-apply-replacements 不可用或合并失败。
    """
    work_dir = tempfile.mkdtemp(prefix="standardize-tidy-")
    try:
        apply_dir = os.path.join(work_dir, "fixes")
        copy_dir = os.path.join(work_dir, "files")
        os.makedirs(apply_dir)
        os.makedirs(copy_dir)
        staged = os.path.join(copy_dir, os.path.basename(path))
        shutil.copyfile(path, staged)
        bases = [cfg["root"], os.path.dirname(path)]
        if compile_dir:
            bases.append(compile_dir)
        forms = _fix_path_forms(path, bases)
        ignored = os.path.join(work_dir, _PLACEHOLDER_NAME)
        for index, yaml_text in enumerate(yamls):
            rewritten, _dropped = _rewrite_fix_paths(
                yaml_text, forms, staged, ignored)
            target = os.path.join(apply_dir, "{0}.yaml".format(index))
            with open(target, "w", encoding="utf-8", newline="") as stream:
                stream.write(rewritten)
        apply_tool = resolve_apply_replacements(cfg["clang_tidy_path"])
        result = run_command([apply_tool, apply_dir], cfg["root"])
        if result.returncode != 0:
            raise StandardizeError(
                "{0} failed for {1}: {2}".format(
                    _APPLY_TOOL_NAME, path,
                    result.stderr.strip() or result.stdout.strip()
                    or "exit code {0}".format(result.returncode)))
        updated = Path(staged).read_bytes()
        # 插入行跟随源文件行尾（H2S-05）：CAR 写入的 ReplacementText 用 LF。
        return _restore_line_endings(updated, Path(path).read_bytes())
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _compile_directories(compile_dir):
    """返回编译数据库里所有条目的工作目录（去重、排序）。

    clang-tidy 的 fix 里相对 ``FilePath`` 是按产生该诊断的 TU 的编译目录
    解析的（qmake/compiledb 的 ``directory=build`` + ``file=../src/a.cpp``
    会报 ``../src/common.h`` 这类拼写）；合并阶段需要把这些相对路径还原成
    项目内的绝对路径。

    Args:
        compile_dir (str | None): compile_commands.json 所在目录。

    Returns:
        list[str]: 绝对目录列表。
    """
    entries = load_database(compile_dir)
    if not entries:
        return []
    database = database_path(compile_dir)
    directories = []
    seen = set()
    for entry in entries:
        try:
            directory = str(entry_directory(entry, database))
        except (TypeError, ValueError, OSError):
            continue
        key = os.path.normcase(directory)
        if key in seen or not os.path.isdir(directory):
            continue
        seen.add(key)
        directories.append(directory)
    return directories


def _resolve_fix_path(value, bases):
    """把 fix 里的 FilePath 文本解析成绝对路径。

    Args:
        value (str): FilePath 文本（绝对或以某个编译目录为基准的相对路径）。
        bases (list[str]): 候选基准目录，按优先级排列。

    Returns:
        str | None: 存在的文件绝对路径；无法解析时返回 None。
    """
    if not value:
        return None
    if os.path.isabs(value):
        return os.path.normpath(value)
    for base in bases:
        candidate = os.path.normpath(os.path.join(base, value))
        if os.path.isfile(candidate):
            return candidate
    return None


def _target_is_writable(cfg, path):
    """判断 tidy 修复能否安全改写这个目标文件。

    只允许改写项目根内、未被构建/暂存/配置排除的真实普通文件：项目外的
    系统/Qt 头文件和生成文件一律不写（对应诊断组整组丢弃并告警）。

    Args:
        cfg (dict): 完整配置。
        path (str): 目标文件路径。

    Returns:
        bool: 允许改写时返回 True。
    """
    if not path or not os.path.isfile(path):
        return False
    root = cfg["root"]
    if not is_within(root, path) or not is_within_real(root, path):
        return False
    return not discover.is_excluded_path(cfg, path)


def _restore_line_endings(updated, original):
    """让修复插入的行跟随源文件行尾（H2S-05）。

    clang-tidy 的 ``ReplacementText`` 用 ``\\n``，不感知源文件 CRLF：只按
    字节替换会把裸 LF 行插进 CRLF 文件，行尾混杂。纯 CRLF 文件在合并后
    统一回 CRLF；纯 LF 文件保持 LF；混合行尾文件不猜（保持合并结果）。

    Args:
        updated (bytes): 合并后的文件内容。
        original (bytes): 原始文件内容。

    Returns:
        bytes: 行尾风格与原文一致的内容。
    """
    if b"\r\n" not in original:
        return updated
    if b"\n" in original.replace(b"\r\n", b""):
        return updated
    return updated.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def merge_exports(cfg, exports, compile_dir=None):
    """合并全部 TU 的 tidy fix，返回每个目标文件的新内容。

    一条诊断的替换必须整组应用（跨文件也一样）。这里先按诊断组判定目标
    文件是否都允许改写：任一目标不允许就整组丢弃并计数，剩下的替换统一
    改写到目标文件临时副本，交给 clang-apply-replacements 一次合并
    （官方工具负责去重、冲突检测与报错）。

    Args:
        cfg (dict): 完整配置。
        exports (list[dict]): 每项 ``{"path": 源文件绝对路径,
            "yamls": export_fix_yaml() 的结果}``。
        compile_dir (str | None): compile_commands.json 所在目录。

    Returns:
        dict: ``{"changes": {文件身份键: {"path", "real",
        "original", "updated"}}, "applied_groups": int,
        "skipped_groups": int, "skipped_targets": list[str]}``；
        ``changes`` 只含内容确实变化的文件（含未被 standardize 处理、但被
        跨文件修复命中的项目文件）。

    Raises:
        StandardizeError: clang-apply-replacements 不可用，或合并出现冲突
            （官方工具以非 0 退出）。
    """
    root = os.path.abspath(cfg["root"])
    compile_dirs = _compile_directories(compile_dir)
    targets = {}
    plans = []
    skipped_groups = 0
    applied_groups = 0
    skipped_targets = []
    for export in exports:
        tu = export["path"]
        bases = [os.path.dirname(tu)]
        bases.extend(compile_dirs)
        bases.append(root)
        if compile_dir:
            bases.append(compile_dir)
        for yaml_text in export.get("yamls") or []:
            _main, groups = parse_fix_yaml(yaml_text)
            decisions = []
            for group in groups:
                resolved = []
                rejected = False
                for _index, _prefix, value in group:
                    target = _resolve_fix_path(value, bases)
                    if target is None or not _target_is_writable(cfg, target):
                        rejected = True
                        display = value
                        if target is not None:
                            try:
                                display = os.path.relpath(target, root)
                            except ValueError:
                                display = target
                        if display not in skipped_targets:
                            skipped_targets.append(display)
                        break
                    resolved.append(target)
                if rejected:
                    skipped_groups += 1
                    decisions.append(None)
                    continue
                decisions.append(resolved)
                applied_groups += 1
                for target in resolved:
                    real = os.path.realpath(target)
                    # 按文件身份去重：macOS/Windows 大小写不敏感文件系统上
                    # 同一文件的不同拼写要落到同一个目标副本。
                    key = pathkey.file_key(target)
                    if key in targets:
                        continue
                    targets[key] = {
                        "path": target,
                        "real": real,
                        "original": Path(target).read_bytes(),
                        "mode": os.stat(target).st_mode,
                    }
            plans.append((yaml_text, groups, decisions))

    changes = {}
    if targets:
        work_dir = tempfile.mkdtemp(prefix="standardize-tidy-merge-")
        try:
            copy_dir = os.path.join(work_dir, "files")
            apply_dir = os.path.join(work_dir, "fixes")
            os.makedirs(copy_dir)
            os.makedirs(apply_dir)
            copies = {}
            for index, (key, info) in enumerate(sorted(targets.items())):
                suffix = os.path.splitext(info["path"])[1] or ".txt"
                copy_path = os.path.join(
                    copy_dir, "{0:04d}{1}".format(index, suffix))
                with open(copy_path, "wb") as stream:
                    stream.write(info["original"])
                copies[key] = copy_path
            placeholder = os.path.join(work_dir, _PLACEHOLDER_NAME)
            for plan_index, (yaml_text, groups, decisions) in enumerate(plans):
                if not any(item is not None for item in decisions):
                    continue
                line_targets = {}
                for group, resolved in zip(groups, decisions):
                    if resolved is None:
                        for index, _prefix, _value in group:
                            line_targets[index] = placeholder
                        continue
                    for (index, _prefix, _value), target in zip(
                            group, resolved):
                        line_targets[index] = copies[
                            pathkey.file_key(target)]
                rewritten = _rewrite_fix_yaml(
                    yaml_text, line_targets, placeholder)
                target = os.path.join(
                    apply_dir, "{0:04d}.yaml".format(plan_index))
                with open(target, "w", encoding="utf-8",
                          newline="") as stream:
                    stream.write(rewritten)
            apply_tool = resolve_apply_replacements(cfg["clang_tidy_path"])
            result = run_command([apply_tool, apply_dir], cfg["root"])
            if result.returncode != 0:
                detail = (result.stderr.strip() or result.stdout.strip()
                          or "exit code {0}".format(result.returncode))
                raise StandardizeError(
                    "cannot merge cross-file tidy fixes: {0}".format(detail))
            for key, info in targets.items():
                with open(copies[key], "rb") as stream:
                    updated = stream.read()
                if updated == info["original"]:
                    continue
                changes[key] = {
                    "path": info["path"],
                    "real": info["real"],
                    "original": info["original"],
                    "updated": _restore_line_endings(
                        updated, info["original"]),
                    "mode": info["mode"],
                }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "changes": changes,
        "applied_groups": applied_groups,
        "skipped_groups": skipped_groups,
        "skipped_targets": skipped_targets,
    }


def tidy_file(cfg, path, compile_dir):
    """对单个文件运行 clang-tidy，并返回应用了本文件修复的内容。

    先用 ``--export-fixes`` 导出一个 fix YAML，再交给官方
    ``clang-apply-replacements`` 合并落盘。两者都只作用于临时目录里的当前
    文件副本，因此源文件在 --apply 之前不会被写入，被 include 的项目头文件、
    Qt 头文件或其它文件也不会被顺带修改；``--check`` 与并行处理因此安全。

    跨文件的诊断组（同一诊断的替换里出现别的文件）在这里**整组丢弃**：
    只应用当前文件那半边会写出不可编译的半截工程（H2S-02）。standardize
    流水线不使用本函数做最终写回，而是由 :func:`merge_exports` 先做全局
    合并，再把每个文件的结果交给处理流水线。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        compile_dir (str | None): compile_commands.json 所在目录；不可用时
            为 None。

    Returns:
        bytes: 应用本文件 fix 后的 UTF-8 内容。

    Raises:
        StandardizeError: clang-tidy/clang-apply-replacements 不可用、执行
            失败或导出的 fix 无法合并。
    """
    yamls = export_fix_yaml(cfg, path, compile_dir)
    if not yamls:
        return Path(path).read_bytes()
    return _apply_current_file_only(cfg, path, yamls, compile_dir)
