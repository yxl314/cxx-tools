# -*- coding: utf-8 -*-
"""改名的判卷：重检、幂等与编译。

四道检查里，重检与幂等用 clang-tidy，编译用 ``rename_compile`` 配置的
命令。判卷必须用**项目原始配置**：派生配置要求标记前缀，用它会把自己
刚改好的名字全部报一遍。
"""

import os
import unicodedata
import re
from concurrent.futures import ThreadPoolExecutor

from cxx_tools.common.compile_db.tidy import (
    TIDY_PARSE_FAILURE_MARKERS)
from cxx_tools.common.exit_codes import (EXIT_CANNOT_EXECUTE,
                                         EXIT_COMMAND_MISSING, EXIT_TIMEOUT)
from cxx_tools.common.process import run_command

from ..errors import StandardizeError


# 一条命名告警：``...: warning: ... [readability-identifier-naming]``。
# 项目开 ``WarningsAsErrors`` 时 clang-tidy 会把诊断升级成 ``error:``，并在
# 检查名后追加 ``,-warnings-as-errors``（``[readability-identifier-naming,
# -warnings-as-errors]``）；只认 ``warning:`` + 精确后缀会把升级后的违规全部
# 漏掉，判卷"0 违规"假通过（V8）。
_NAMING_WARNING = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?P<column>\d+): (?:warning|error): .*"
    r"\[readability-identifier-naming(?:,[^\]]*)?\]\s*$")

# 编译器诊断："use of undeclared identifier 'x'; did you mean 'y'?" 与
# "class 'C' has no member named 'x'; did you mean 'y'?"。引号可能是 ASCII
# 或 Unicode 单引号，两种都认。
_ERROR_LINE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?P<column>\d+): (?:error|Error): "
    r"(?P<message>.*)$")
_QUOTED = re.compile(r"['\u2018\u2019\"](?P<name>[A-Za-z_]\w*)"
                     r"['\u2018\u2019\"]")
_MEAN = re.compile(r"did you mean ['\u2018\u2019\"](?P<name>[A-Za-z_]\w*)"
                   r"['\u2018\u2019\"]")


_CODE_LINE = re.compile(r"^\s*\d+ \| ?(?P<text>.*)$")

# 错误行之后最多看 3 行找源码行（诊断块可能夹着 ``In file included``）。
_CODE_LINE_WINDOW = 3


def iter_errors(output):
    """逐条产出编译器错误：文件、行、列、消息，以及对应的源码行。

    GCC/Clang 的诊断块形如::

        file:line:col: error: message
          123 |     source text
              |     ^~~~

    改名判卷与"后果型报错修复"都要按同一套口径解析；这里只解析一次，
    后者需要 ``source text`` 来定位报错位置上的标识符。

    Args:
        output (str): 编译器输出。

    Yields:
        tuple[str, int, int, str, str]: ``(文件, 行, 列, 消息, 源码行)``；
        源码行取不到时为空串。
    """
    lines = output.splitlines()
    for index, line in enumerate(lines):
        match = _ERROR_LINE.match(line.strip())
        if match is None:
            continue
        code = ""
        for candidate in lines[index + 1:index + 1 + _CODE_LINE_WINDOW]:
            code_match = _CODE_LINE.match(candidate)
            if code_match is not None:
                code = code_match.group("text")
                break
        yield (match.group("file"), int(match.group("line")),
               int(match.group("column")), match.group("message"), code)


def _run_tidy(tidy, database, header_filter, tu, config_file=None):
    """跑一次 clang-tidy（只读，不导出）。

    导出与派生配置都用显式 ``--config-file``（集中存放的 ``.clang-tidy``
    由 ``clang_tidy_config`` 指定）；判卷也必须用同一份规则文件，否则
    clang-tidy 就近查找可能读到另一份/空规则，判卷假通过（M1）。

    Args:
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库目录。
        header_filter (str): 头文件过滤正则。
        tu (str): 翻译单元。
        config_file (str | None): 显式规则文件路径；None 表示用 clang-tidy
            自己的就近查找（与导出/派生配置的缺省行为一致）。

    Returns:
        cxx_tools.common.process.CommandResult: 执行结果。

    Raises:
        StandardizeError: TU 解析失败（源码已经被改坏）。
    """
    command = [tidy, "--header-filter=" + header_filter]
    if config_file:
        command.append("--config-file=" + config_file)
    command.extend(["-p", database, tu])
    result = run_command(command)
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    if result.returncode in (EXIT_TIMEOUT, EXIT_CANNOT_EXECUTE,
                             EXIT_COMMAND_MISSING) or any(
            marker in output for marker in TIDY_PARSE_FAILURE_MARKERS):
        first = output.strip().splitlines()
        raise StandardizeError(
            "verification failed: clang-tidy cannot process {0}{1}".format(
                tu, ": " + first[0] if first else ""))
    return result


def detect(scope, tidy, database, skip_names=(), workers=1,
           config_file=None):
    """用项目原始配置重跑命名检测。

    Args:
        scope (Scope): 作用域。
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库目录。
        skip_names (Iterable[str]): 按设计不改的旧名（如下划线开头的
            符号）；这些名字的告警不计入"残留违规"。
        workers (int): 并发数（线程）；1 表示顺序执行。
        config_file (str | None): 判卷用的显式规则文件，与导出口径一致。

    Returns:
        list[str]: 命名违规（``文件:行:列`` 形式的显示文本）。
    """
    def violations_for(tu):
        found = []
        result = _run_tidy(tidy, database, scope.header_filter, tu,
                           config_file)
        output = (result.stdout or "") + "\n" + (result.stderr or "")
        base = scope.tu_directories.get(os.path.realpath(tu)) or scope.root
        for line in output.splitlines():
            match = _NAMING_WARNING.match(line.strip())
            if match is None:
                continue
            path = match.group("file")
            absolute = path if os.path.isabs(path) else os.path.normpath(
                os.path.join(base, path))
            if not scope.contains(absolute):
                # --header-filter 的正则匹配的是 clang-tidy 报的原始拼写，
                # "../../public/x.h" 这类相对拼写可能前缀命中工程根；再按
                # 文件身份判一次作用域（大小写不敏感文件系统上同一文件的
                # 不同拼写不能互相误伤）。
                continue
            name_match = _NAMING_NAME.search(line)
            if (name_match is not None
                    and name_match.group("name") in skip_names):
                continue
            found.append("{0}:{1}:{2}".format(
                scope.display(absolute), match.group("line"),
                match.group("column")))
        return found

    if workers <= 1 or len(scope.tus) <= 1:
        violations = [item for tu in scope.tus
                      for item in violations_for(tu)]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            violations = [item for group in pool.map(violations_for,
                                                     scope.tus)
                          for item in group]
    return sorted(set(violations))


def detect_clean(scope, tidy, database, skip_names=(), workers=1,
                 config_file=None):
    """重跑检测并要求 0 违规。

    Args:
        scope (Scope): 作用域。
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库目录。
        skip_names (Iterable[str]): 按设计不改、不计入残留违规的旧名。
        workers (int): 并行跑 clang-tidy 的进程数。
        config_file (str | None): 判卷用的显式规则文件，与导出口径一致。

    Raises:
        StandardizeError: 仍有命名违规（附前若干条）。
    """
    violations = detect(scope, tidy, database, skip_names, workers,
                        config_file)
    if violations:
        preview = "\n".join("  " + item for item in violations[:20])
        more = "" if len(violations) <= 20 else "\n  ... {0} more".format(
            len(violations) - 20)
        raise StandardizeError(
            "{0} naming violation(s) remain after rename:\n{1}{2}".format(
                len(violations), preview, more))


_NAMING_NAME = re.compile(r"'(?P<name>[A-Za-z_]\w*)'")

_MEMBER_HINTS = ("has no member named", "no member named",
                 "does not have any field named")


# 成员缺失但没有 "did you mean" 的报错（GCC 构造函数初始化列表常见）。
_MISSING_MEMBER = re.compile(
    r"(?:does not have any field named|has no member named|no member named) "
    r"['\u2018\u2019\"](?P<name>[A-Za-z_]\w*)['\u2018\u2019\"]")

# Clang 风格：``no member named 'x' in 'T'``。旧名在类型名**前面**，不能
# 像 GCC 的 ``'T' has no member named 'x'`` 那样取最后一个引号名，否则会把
# 类型名当成旧名、把本可修复的成员访问判成"不可修复"。
_NO_MEMBER_IN = re.compile(
    r"no member named ['\u2018\u2019\"](?P<name>[A-Za-z_]\w*)"
    r"['\u2018\u2019\"] in ")


def _old_name(message, quoted, renames=None, member_renames=None, finals=None):
    """从 "did you mean" 之前的引号名里挑出被改名的旧名。

    ``quoted`` 是消息里按出现顺序排列的候选名。三种取法按精确度递降：

    1. 按消息形状：``no member named 'x' in 'T'`` 取 ``x``（Clang）；
    2. 从右往左取第一个出现在改名计划（renames/finals/member_renames）
       里的名字：GCC 的 ``'T' has no member named 'x'`` 与
       ``'x' was not declared in this scope`` 都适用；
    3. 都不命中时退回最后一个引号名（历史行为）。

    Args:
        message (str): 编译器错误消息（已截到 "did you mean" 之前）。
        quoted (list[str]): 消息里的引号标识符（按出现顺序）。
        renames (dict[str, str] | None): 改名计划（全部 kind）。
        member_renames (dict[str, str] | None): 成员/字段改名子集。
        finals (dict[str, set[str]] | None): 旧名的全部可能终名。

    Returns:
        str: 旧名。
    """
    shape = _NO_MEMBER_IN.search(message)
    if shape is not None:
        return shape.group("name")
    known = set(renames or ())
    known.update(member_renames or ())
    known.update(finals or ())
    for name in reversed(quoted):
        if name in known:
            return name
    return quoted[-1]


def parse_repairs(output, renames, callable_renames=None,
                  member_renames=None, finals=None, rejected=None):
    """从编译错误里提取需要定点修复的标识符。

    编译器只负责**定位**（文件/行/列/旧名）；新名以改名计划为准：

    * 旧名只有一种终名时，直接用它，不依赖编译器建议文本（GCC 可能建议
      一个"拼写相近但没有被计划选中"的名字，例如 ``out_addr`` 建议成
      ``t_addr``，而计划终名是 ``t_out_addr``）；
    * 旧名有多种终名（同名成员与参数）时：成员访问错误按成员终名修，
      否则只接受编译器建议且建议必须在终名集合里；无法判定就拒绝并记录
      原因，交给人工清单；
    * 没有终名映射（旧调用方式）时保持保守策略：只认与计划一致的
      callable/member 建议。

    Args:
        output (str): 编译器输出。
        renames (dict[str, str]): 改名计划（全部 kind）。
        callable_renames (dict[str, str] | None): 函数/方法改名子集。
        member_renames (dict[str, str] | None): 成员改名子集（成员的"未声明
            标识符"建议也接受，GCC 对成员访问的措辞并不总是带 member）。
        finals (dict[str, set[str]] | None): 旧名的全部可能终名；给了就按
            "计划终名"判断，不再要求建议文本一致。
        rejected (list | None): 收集无法安全修复的候选，元素为
            ``(文件, 行, 旧名, 原因)``。

    Returns:
        list[tuple[str, int, int, str, str]]:
        ``(文件, 行, 列, 旧名, 新名)`` 列表。
    """
    repairs = []

    def _reject(file, line, old, reason):
        if rejected is not None:
            rejected.append((file, line, old, reason))

    for file, line_no, column, message, _code in iter_errors(output):
        old = None
        target = None
        mean = _MEAN.search(message)
        if mean is None:
            missing = _MISSING_MEMBER.search(message)
            if missing is None:
                continue
            old = missing.group("name")
            target = (member_renames or {}).get(old)
            if target is None:
                candidates = None if finals is None else finals.get(old)
                if candidates is not None and len(candidates) == 1:
                    target = next(iter(candidates))
                else:
                    _reject(file, line_no, old,
                            "member target is not in the plan")
                    continue
            repairs.append((file, line_no, column, old, target))
            continue
        quoted = [item.group("name")
                  for item in _QUOTED.finditer(message[:mean.start()])]
        if not quoted:
            continue
        old = _old_name(message[:mean.start()], quoted, renames,
                        member_renames, finals)
        suggested = mean.group("name")
        candidates = None if finals is None else finals.get(old)
        if candidates is not None:
            if len(candidates) == 1:
                # 计划终名唯一：编译器建议只用于定位，不能覆盖计划。
                target = next(iter(candidates))
            elif suggested in candidates:
                target = suggested
            elif (old in (member_renames or {})
                  and any(hint in message for hint in _MEMBER_HINTS)):
                target = member_renames[old]
            else:
                _reject(file, line_no, old,
                        "ambiguous final: {0}".format(
                            ", ".join(sorted(candidates))))
                continue
        else:
            if renames.get(old) != suggested:
                _reject(file, line_no, old,
                        "suggestion {0!r} is not the planned name".format(
                            suggested))
                continue
            if old not in (callable_renames or {}) and old not in (
                    member_renames or {}) and not any(
                    hint in message for hint in _MEMBER_HINTS):
                _reject(file, line_no, old,
                        "old name is not callable/member")
                continue
            target = suggested
        if target == old:
            continue
        repairs.append((file, line_no, column, old, target))
    return repairs


def display_column(line, offset):
    """把行内字节偏移换算成 GCC 的 1-based 显示列号。

    GCC 默认的 ``-fdiagnostics-column-unit=display`` 按显示列计：Tab 展开到
    下一个 8 的倍数，CJK 等宽字符占两列。``-fdiagnostics-column-unit=byte``
    才是字节列。修复定位必须两种口径都认，否则缩进用 Tab 的文件（本项目
    几乎全是）会算错列号，同一行有两个同名标识符时无法判断该改哪个。

    Args:
        line (bytes): 单行源码字节（不含换行）。
        offset (int): 该行内的字节偏移。

    Returns:
        int: 1-based 显示列号。
    """
    text = line[:offset].decode("utf-8", "replace")
    column = 1
    for char in text:
        if char == "\t":
            column += 8 - (column - 1) % 8
            continue
        if unicodedata.east_asian_width(char) in ("W", "F"):
            column += 2
            continue
        if unicodedata.combining(char):
            continue
        column += 1
    return column


def line_starts(data):
    """返回每行起始位置的字节偏移。

    Args:
        data (bytes): 文件内容。

    Returns:
        list[int]: 第 i 项是第 i+1 行（1 起）的起始字节偏移。
    """
    starts = [0]
    index = 0
    while True:
        index = data.find(b"\n", index)
        if index < 0:
            break
        index += 1
        starts.append(index)
    return starts


def _line_span(data, line, starts):
    """按行号取 ``(行首偏移, 该行内容)``。

    Args:
        data (bytes): 文件内容。
        line (int): 行号（1 起）。
        starts (list[int]): 预计算的行起始偏移。

    Returns:
        tuple[int, bytes] | None: 行号越界时为 None。
    """
    if line < 1 or line > len(starts):
        return None
    start = starts[line - 1]
    end = data.find(b"\n", start)
    if end < 0:
        end = len(data)
    return start, data[start:end]


def repair_offset(data, line, column, old, starts=None):
    """把编译器行列号换算成字节偏移。

    同一行有多个同名标识符时按显示列（Tab 展开、CJK 双宽）逐个比对，不能
    把 ``column - 1`` 直接当字节偏移用：行内有 CJK 时显示列小于字节偏移，
    快捷判断可能命中**另一个**同名 token。匹配不到就返回 None，由调用方
    决定是否跳过（宁可不改也不按最近列盲改）。

    Args:
        data (bytes): 文件当前内容。
        line (int): 行号（1 起）。
        column (int): 列号（1 起）。
        old (str): 旧标识符。
        starts (list[int] | None): 预计算的行起始偏移；给了就复用，
            不再重扫整个文件。

    Returns:
        int | None: 字节偏移；无法确定时返回 None。
    """
    starts = line_starts(data) if starts is None else starts
    span = _line_span(data, line, starts)
    if span is None:
        return None
    start, content = span
    needle = old.encode("utf-8")
    offsets = []
    index = content.find(needle)
    while index >= 0:
        before = content[index - 1:index]
        after = content[index + len(needle):index + len(needle) + 1]
        if (not before or not (before.isalnum() or before == b"_")) and (
                not after or not (after.isalnum() or after == b"_")):
            offsets.append(index)
        index = content.find(needle, index + 1)
    if len(offsets) == 1:
        return start + offsets[0]
    # GCC 默认按显示列报位置；缩进用 Tab 或行内有中文时，显示列与字节列
    # 不同。逐个候选比显示列，命中即可精确到具体那一个同名标识符。
    for offset in offsets:
        if display_column(content, offset) == column:
            return start + offset
    return None


def line_offsets(data, line, name, starts=None):
    """返回某一行里某标识符的全部字节偏移。

    Args:
        data (bytes): 文件内容。
        line (int): 行号（1 起）。
        name (str): 标识符。
        starts (list[int] | None): 预计算的行起始偏移；给了就复用，
            不再重扫整个文件。

    Returns:
        list[int]: 字节偏移列表；行号越界或没有时为空。
    """
    starts = line_starts(data) if starts is None else starts
    span = _line_span(data, line, starts)
    if span is None:
        return []
    start, content = span
    needle = name.encode("utf-8")
    result = []
    index = content.find(needle)
    while index >= 0:
        before = content[index - 1:index]
        after = content[index + len(needle):index + len(needle) + 1]
        if (not before or not (before.isalnum() or before == b"_")) and (
                not after or not (after.isalnum() or after == b"_")):
            result.append(start + index)
        index = content.find(needle, index + 1)
    return result


