# -*- coding: utf-8 -*-
"""clang-tidy 调用，以及把它的 fixit 应用到源码。"""

import os
import re
import shutil
import tempfile

from cxx_tools.common import host
from cxx_tools.common.compile_db import (database_compiler,
                                         tidy_target_arguments)
from cxx_tools.common.paths import is_absolute_path

from .config import resolve_clang_tidy
from .errors import StandardizeError
from .tool_run import run_tool


# clang-tidy 的带位置诊断行：``<file>:<line>:<column>: error: ...``。
# 只统计 error / fatal error，notes 和 warnings 不算，避免把普通告警
# 误判成框架兼容性问题。用 search 而不是整行 match，是因为调用方可能把
# stderr 包进 "clang-tidy failed for <file>: ..." 这类前缀消息里；路径部分
# 不允许出现冒号（Windows 盘符单独处理），从而能跳过前缀里的其它冒号。
_DIAGNOSTIC_LOCATION_RE = re.compile(
    r"(?<!\S)(?P<path>(?:[A-Za-z]:)?[^:\n]+?):"
    r"(?P<line>\d+):(?P<column>\d+):\s+(?:fatal error|error):")

# clang 诊断里的 Windows 绝对路径（盘符 + 分隔符）与 POSIX 绝对路径。
_WINDOWS_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[/\\]")


def _iter_diagnostic_paths(output):
    """从 clang-tidy 输出里取出每条 error 的诊断文件路径。

    Args:
        output (str): clang-tidy 的 stderr/stdout 文本。

    Yields:
        str: 诊断位置里的文件路径。
    """
    if not isinstance(output, str):
        return
    for line in output.splitlines():
        match = _DIAGNOSTIC_LOCATION_RE.search(line)
        if match:
            # 包装消息里诊断行前面可能残留空格，去掉后再判断是否在项目内。
            yield match.group("path").strip()


def _path_inside_project(path, root):
    """判断诊断文件路径是否位于项目根目录内。

    诊断路径可能是绝对路径（POSIX 或 Windows 风格）或相对于项目根目录的
    路径。这里用字符串规范化比较而不是 os.path，便于在 POSIX 上正确识别
    Windows 路径，也让测试可以跨平台构造样例。

    Args:
        path (str): 诊断文件路径。
        root (str): 项目根目录。

    Returns:
        bool: 路径在项目内（或为相对路径）时返回 True。
    """
    candidate = path.replace("\\", "/")
    if not (candidate.startswith("/") or _WINDOWS_ABSOLUTE_RE.match(candidate)):
        # 相对路径是 clang-tidy 以项目根为 cwd 时打印的项目内文件。
        return True
    project = os.path.abspath(root).replace("\\", "/").rstrip("/")
    candidate = candidate.lower()
    project = project.lower()
    return candidate == project or candidate.startswith(project + "/")


def framework_header_advice(output, root):
    """解析 clang-tidy 输出，错误集中在框架/系统头文件时给出定向建议。

    clang 版本过新时（如 clang >= 16 对 Qt 5.6 的 QFlags 宏）会在 Qt/系统
    头文件里成片报 clang-diagnostic-error，错误文本看不出是工具版本问题。
    这里统计 ``error`` 诊断文件的位置：只有项目外错误严格多于项目内错误
    （或项目内没有错误）时才给建议，普通源码错误不会命中。

    Args:
        output (str): clang-tidy 的 stderr/stdout 文本。
        root (str): 项目根目录。

    Returns:
        str | None: 给用户的定向建议；判断不了或错误在项目内时返回 None。
    """
    inside = 0
    outside = 0
    for path in _iter_diagnostic_paths(output):
        if _path_inside_project(path, root):
            inside += 1
        else:
            outside += 1
    if outside == 0 or outside <= inside:
        return None
    return (
        "errors are concentrated in system/framework headers outside the "
        "project ({0} outside vs {1} inside); this usually means the "
        "clang-tidy version is incompatible with the framework headers "
        "(e.g. clang >= 16 vs Qt 5.6 QFlags). Pin an older version, e.g. "
        "clang_tidy = [\"clang-tidy-17\", \"clang-tidy\"]".format(
            outside, inside))


_YAML_ESCAPES = {
    "0": "\0", "a": "\a", "b": "\b", "t": "\t", "n": "\n",
    "v": "\v", "f": "\f", "r": "\r", "e": "\x1b", '"': '"',
    "\\": "\\", "/": "/", " ": " ", "N": "\u0085", "_": "\u00a0",
    "L": "\u2028", "P": "\u2029",
}


def _decode_yaml_scalar(value):
    """解析 clang-tidy 导出的 YAML 标量。

    Args:
        value (str): YAML 标量文本。

    Returns:
        str: 解码后的字符串。

    Raises:
        StandardizeError: 十六进制转义不完整。
    """
    value = value.strip()
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        body = value[1:-1]
        result = []
        index = 0
        while index < len(body):
            char = body[index]
            if char != "\\":
                result.append(char)
                index += 1
                continue
            index += 1
            if index >= len(body):
                result.append("\\")
                break
            escape = body[index]
            index += 1
            if escape in _YAML_ESCAPES:
                result.append(_YAML_ESCAPES[escape])
            elif escape in ("x", "u", "U"):
                width = {"x": 2, "u": 4, "U": 8}[escape]
                digits = body[index:index + width]
                if len(digits) != width:
                    raise StandardizeError(
                        "invalid YAML escape in clang-tidy fixes")
                result.append(chr(int(digits, 16)))
                index += width
            else:
                result.append(escape)
        return "".join(result)
    return value


def _parse_fixits(path):
    """解析 clang-tidy --export-fixes 生成的 YAML 文件。

    Args:
        path (str): YAML 文件路径。

    Returns:
        list[dict]: 每项包含 ``file_path``、``offset``、``length``、``text``。
    """
    with open(path, "r", encoding="utf-8", errors="replace") as stream:
        lines = stream.read().splitlines()
    fixes = []
    current = None
    index = 0
    while index < len(lines):
        line = lines[index]
        match = re.match(r"^\s*-\s+FilePath:\s*(.*)$", line)
        if match:
            if current is not None:
                fixes.append(current)
            current = {
                "file_path": _decode_yaml_scalar(match.group(1)),
                "offset": None,
                "length": None,
                "text": None,
            }
            index += 1
            continue
        if current is not None:
            match = re.match(r"^\s+Offset:\s*(\d+)\s*$", line)
            if match:
                current["offset"] = int(match.group(1))
                index += 1
                continue
            match = re.match(r"^\s+Length:\s*(\d+)\s*$", line)
            if match:
                current["length"] = int(match.group(1))
                index += 1
                continue
            match = re.match(r"^(\s+)ReplacementText:\s*(.*)$", line)
            if match:
                indent = len(match.group(1))
                value = match.group(2).strip()
                if value in ("|", "|-", "|+", ">", ">-", ">+"):
                    block = []
                    index += 1
                    while index < len(lines):
                        block_line = lines[index]
                        leading = len(block_line) - len(block_line.lstrip(" "))
                        if block_line.strip() and leading <= indent:
                            break
                        block.append(block_line[min(len(block_line), indent + 2):])
                        index += 1
                    if value.startswith("|"):
                        text = "\n".join(block)
                    else:
                        text = " ".join(part.strip() for part in block)
                    if value.endswith("-"):
                        text = text.rstrip("\n")
                    elif value.endswith("+"):
                        text += "\n"
                    else:
                        text = text.rstrip("\n") + "\n"
                    current["text"] = text
                    continue
                current["text"] = _decode_yaml_scalar(value)
        index += 1
    if current is not None:
        fixes.append(current)
    return [
        fix for fix in fixes
        if fix["offset"] is not None and fix["length"] is not None
        and fix["text"] is not None
    ]


def _apply_target_fixes(data, path, fixes, bases):
    """把属于当前文件的 fix 应用到给定字节内容，返回新内容。

    clang-tidy 的 --fix 会连带修改被 include 的头文件，包括第三方和 Qt
    头文件；standardize 改为导出 fix，再只应用当前文件的部分。这里只做
    内存变换，不读写源文件——调用方决定结果是否落地。

    Args:
        data (bytes): 源文件原始内容。
        path (str): 源文件路径，用于匹配 fix 的 ``FilePath``。
        fixes (list[dict]): :func:`_parse_fixits` 的结果。
        bases (list[str]): 相对 ``FilePath`` 的解析基准目录，按顺序尝试。

    Returns:
        bytes: 应用当前文件 fix 后的内容；没有匹配的 fix 时原样返回。

    Raises:
        StandardizeError: fix 偏移非法、重叠或越过文件末尾。
    """
    target = os.path.realpath(path)
    selected = []
    for fix in fixes:
        file_path = fix["file_path"]
        if is_absolute_path(file_path):
            candidates = [file_path]
        else:
            candidates = [os.path.join(base, file_path) for base in bases]
        if any(os.path.realpath(candidate) == target
               for candidate in candidates):
            selected.append(fix)
    if not selected:
        return data

    selected.sort(key=lambda item: item["offset"])
    output = bytearray()
    position = 0
    for fix in selected:
        start = fix["offset"]
        length = fix["length"]
        end = start + length
        if start < position or length < 0 or end > len(data):
            raise StandardizeError(
                "invalid or overlapping clang-tidy fix for {0}".format(path))
        output.extend(data[position:start])
        output.extend(fix["text"].encode("utf-8"))
        position = end
    output.extend(data[position:])
    return bytes(output)


def tidy_file(cfg, path, compile_dir):
    """对单个文件运行 clang-tidy，并返回只应用了本文件修复的内容。

    使用 --export-fixes 而不是 --fix，避免 clang-tidy 顺带修改被 include
    的第三方头文件、Qt 头文件或项目内其他文件；修复只在内存里应用，源文件
    全程不被写入，因此 ``--check`` 与并行处理都不会短暂改动源码。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        compile_dir (str | None): compile_commands.json 所在目录；不可用时
            为 None。

    Returns:
        bytes: 应用本文件 fix 后的 UTF-8 内容。

    Raises:
        StandardizeError: clang-tidy 不可用、执行失败或 fix 数据非法。
    """
    executable = cfg.get("clang_tidy_path")
    if not executable:
        # 直接调用 tidy_file 的场景（测试/外部复用）没有预解析结果，按
        # clang_tidy_candidates 现场解析一次。
        executable = resolve_clang_tidy(cfg)
    temp_dir = tempfile.mkdtemp(prefix="standardize-tidy-")
    try:
        fix_path = os.path.join(temp_dir, "fixes.yaml")
        command = [executable, "--quiet", "--export-fixes=" + fix_path]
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
            empty_db = os.path.join(temp_dir, "no-compile-db")
            os.makedirs(empty_db, exist_ok=True)
            command.extend(["-p", empty_db])
        # Windows + MinGW 编译数据库：补 --target，让 pip 版 clang-tidy 不再按
        # MSVC 目标解析标准库。编译器从数据库首条命令读取；只有确认是
        # MinGW/GCC 家族才追加（audit 与 standardize 共用同一实现）。这里先按
        # 平台短路，避免 POSIX 上每个文件都重复解析整个编译数据库。用户配置的
        # 参数之后追加，可以覆盖/补充。
        if host.is_windows():
            command.extend(tidy_target_arguments(
                database_compiler(compile_dir), cfg.get("tidy_extra_args")))
        command.extend(cfg.get("tidy_extra_args") or [])
        command.append(path)
        code, stdout, stderr = run_tool(command, cfg["root"])
        if code != 0:
            raise StandardizeError(
                "clang-tidy failed for {0}: {1}".format(
                    path, stderr.strip() or stdout.strip()))

        fix_files = []
        if os.path.isfile(fix_path):
            fix_files.append(fix_path)
        elif os.path.isdir(fix_path):
            for name in sorted(os.listdir(fix_path)):
                candidate = os.path.join(fix_path, name)
                if os.path.isfile(candidate) and name.endswith(".yaml"):
                    fix_files.append(candidate)
        fixes = []
        for item in fix_files:
            fixes.extend(_parse_fixits(item))
        bases = [cfg["root"], os.path.dirname(path)]
        if compile_dir:
            bases.append(compile_dir)
        with open(path, "rb") as stream:
            data = stream.read()
        return _apply_target_fixes(data, path, fixes, bases)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
