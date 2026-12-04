# -*- coding: utf-8 -*-
"""clang-tidy 调用，以及用 clang 官方工具把它的 fixit 应用到源码。"""

import os
import re
import shutil
import tempfile
from pathlib import Path

from cxx_tools.common import host
from cxx_tools.common.compile_db.tidy import (database_compiler,
                                              tidy_target_arguments)
from cxx_tools.common.process import run_command
from cxx_tools.common.tools import require_tool_candidates

from .errors import StandardizeError


# 官方合并工具的名字：通常与 clang-tidy 同目录，版本后缀也一致。
_APPLY_TOOL_NAME = "clang-apply-replacements"

# clang-tidy 导出的 fix YAML：诊断位置与每条 replacement 的 FilePath。
# 这里只定位 FilePath 标量并改写到暂存副本，不解析 offset/length/文本，
# 合并、冲突检测与落盘全部交给 clang-apply-replacements。
_FIX_PATH_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<item>-[ \t]+)?FilePath:[ \t]*"
    r"(?P<quote>['\"]?)(?P<value>.*?)(?P=quote)[ \t]*$")

# ReplacementText 可能是 YAML 块标量（多行修复）。块内容是插入的代码，
# 形如 ``FilePath: '...'`` 的代码行不能被当成路径改掉，所以块内整行跳过。
_FIX_BLOCK_SCALAR_RE = re.compile(
    r"^[ \t]*ReplacementText:[ \t]*[|>][+-]?[ \t]*$")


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

    clang-tidy 的路径几乎总是单引号标量（单引号内只有 ``''`` 需要还原）；
    含引号等特殊字符时可能用双引号，反斜杠在双引号里会被转义，这里只还原
    反斜杠和双引号两种情况。路径里出现其它转义时当作“不是当前文件”处理，
    宁可跳过该条 fix，也不会把源码路径改错。

    Args:
        quote (str): 标量引号字符；无引号时为空字符串。
        value (str): 标量内容。

    Returns:
        str: 去掉引号、还原常见转义后的路径文本。
    """
    if quote == "'":
        return value.replace("''", "'")
    if quote == '"':
        return value.replace("\\\\", "\\").replace('\\"', '"')
    return value


def _rewrite_fix_paths(text, forms, staged, ignored):
    """把 fix YAML 里的 FilePath 改写到暂存副本或占位路径。

    属于当前文件的路径改指暂存副本；其它路径（被 include 的项目头文件、
    Qt/系统头文件）统一改指一个不存在的占位路径，clang-apply-replacements
    会跳过它们。这样官方合并工具只会写临时目录，源码与第三方头文件全程
    不被改动。

    Args:
        text (str): 单个 clang-tidy fix YAML 的内容。
        forms (frozenset[str]): :func:`_fix_path_forms` 的结果。
        staged (str): 当前文件暂存副本路径。
        ignored (str): 不存在的占位路径。

    Returns:
        str: 改写后的 YAML 内容。
    """
    output = []
    block_indent = None
    for line in text.splitlines(True):
        body = line.rstrip("\r\n")
        newline = line[len(body):]
        if block_indent is not None:
            indent = len(body) - len(body.lstrip(" "))
            if body.strip() and indent <= block_indent:
                # 块标量结束，这一行按普通 YAML 继续处理。
                block_indent = None
            else:
                output.append(line)
                continue
        if _FIX_BLOCK_SCALAR_RE.match(body):
            block_indent = len(body) - len(body.lstrip(" "))
            output.append(line)
            continue
        match = _FIX_PATH_LINE_RE.match(body)
        if match is None:
            output.append(line)
            continue
        value = _decode_fix_path(match.group("quote"), match.group("value"))
        if not value:
            output.append(line)
            continue
        target = staged if _normalized_fix_path(value) in forms else ignored
        output.append("{0}{1}FilePath: '{2}'{3}".format(
            match.group("indent"), match.group("item") or "",
            target.replace("'", "''"), newline))
    return "".join(output)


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


def _prepare_apply_directory(fix_files, path, bases, work_dir):
    """构造只指向当前文件暂存副本的 fix 目录。

    clang-apply-replacements 按 YAML 里的 FilePath 原地写文件；standardize
    在 --apply 之前不能改动源码，所以先把当前文件复制成暂存副本，再把 fix
    里属于当前文件的路径改指副本，其余路径改指不存在的占位路径。

    Args:
        fix_files (list[str]): clang-tidy 导出的 YAML 文件。
        path (str): 当前文件绝对路径。
        bases (list[str]): 相对路径解析基准目录。
        work_dir (str): 本次调用的临时目录。

    Returns:
        tuple[str, str]: ``(待合并的 fix 目录, 当前文件的暂存副本)``。

    Raises:
        OSError: 暂存目录无法创建或文件无法复制。
    """
    apply_dir = os.path.join(work_dir, "fixes")
    copy_dir = os.path.join(work_dir, "files")
    os.makedirs(apply_dir)
    os.makedirs(copy_dir)
    staged = os.path.join(copy_dir, os.path.basename(path))
    shutil.copyfile(path, staged)
    forms = _fix_path_forms(path, bases)
    ignored = os.path.join(work_dir, "not-the-current-file")
    for index, fix_file in enumerate(fix_files):
        with open(fix_file, "r", encoding="utf-8", errors="replace") as stream:
            text = stream.read()
        target = os.path.join(
            apply_dir, "{0}-{1}".format(index, os.path.basename(fix_file)))
        with open(target, "w", encoding="utf-8", newline="") as stream:
            stream.write(_rewrite_fix_paths(text, forms, staged, ignored))
    return apply_dir, staged


def tidy_file(cfg, path, compile_dir):
    """对单个文件运行 clang-tidy，并返回应用了本文件修复的内容。

    先用 ``--export-fixes`` 导出一个 fix YAML，再交给官方
    ``clang-apply-replacements`` 合并落盘。两者都只作用于临时目录里的当前
    文件副本，因此源文件在 --apply 之前不会被写入，被 include 的项目头文件、
    Qt 头文件或其它文件也不会被顺带修改；``--check`` 与并行处理因此安全。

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
    executable = cfg["clang_tidy_path"]
    work_dir = tempfile.mkdtemp(prefix="standardize-tidy-")
    try:
        fixes_dir = os.path.join(work_dir, "export")
        os.makedirs(fixes_dir)
        # clang-tidy 的 --export-fixes 只接受文件（传目录会报 “Is a directory”），
        # 所以先落成 fixes 目录里的一个 YAML；随后的合并/落盘统一按目录交给
        # clang-apply-replacements。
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
            empty_db = os.path.join(work_dir, "no-compile-db")
            os.makedirs(empty_db, exist_ok=True)
            command.extend(["-p", empty_db])
        # Windows + MinGW 编译数据库：补 --target，让 pip 版 clang-tidy 不按
        # MSVC 目标解析标准库。编译器从数据库首条命令读取；只有确认是
        # MinGW/GCC 家族才追加（audit 与 standardize 共用同一实现）。这里先按
        # 平台短路，避免 POSIX 上每个文件都重复解析整个编译数据库。用户配置的
        # 参数之后追加，可以覆盖/补充。
        if host.is_windows():
            command.extend(tidy_target_arguments(
                database_compiler(compile_dir), cfg.get("tidy_extra_args")))
        command.extend(cfg.get("tidy_extra_args") or [])
        command.append(path)
        result = run_command(command, cfg["root"])
        if result.returncode != 0:
            raise StandardizeError(
                "clang-tidy failed for {0}: {1}".format(
                    path, result.stderr.strip() or result.stdout.strip()))

        fix_files = _exported_fix_files(fixes_dir)
        if not fix_files:
            return Path(path).read_bytes()
        bases = [cfg["root"], os.path.dirname(path)]
        if compile_dir:
            bases.append(compile_dir)
        apply_dir, staged = _prepare_apply_directory(
            fix_files, path, bases, work_dir)
        apply_tool = resolve_apply_replacements(executable)
        result = run_command([apply_tool, apply_dir], cfg["root"])
        if result.returncode != 0:
            raise StandardizeError(
                "{0} failed for {1}: {2}".format(
                    _APPLY_TOOL_NAME, path,
                    result.stderr.strip() or result.stdout.strip()
                    or "exit code {0}".format(result.returncode)))
        return Path(staged).read_bytes()
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
