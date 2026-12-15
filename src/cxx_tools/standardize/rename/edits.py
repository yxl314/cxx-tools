# -*- coding: utf-8 -*-
"""合并多个 TU 的命名修复，并换算成终名。

clang-tidy 给出的替换文本是"标记前缀 + 旧名字"（见
:mod:`cxx_tools.standardize.rename.derived`）。这里做四件事：

* 只保留作用域内的替换，越界即失败、被 exclude 命中的丢弃并告警；
* 同 ``(文件, 偏移, 长度)`` 的替换必须逐字节一致，否则判定非确定性；
* 按 ``rename_swaps`` 把标记换成目标前缀（去前缀就是目标前缀为空）；
* 丢弃"终名等于原名"的空替换，并在渲染时补做宏的预处理残留扫描。
"""

import os
import re

from cxx_tools.common.cpp import strip_cpp_literals

from .. import pathkey
from ..errors import StandardizeError
from .derived import MARKER, marker_for


# 预处理指令里需要跟着改的宏名：整词标识符。
_IDENTIFIER_RE = re.compile(r"\b[A-Za-z_]\w*\b")

_CALLABLE_HINTS = ("function", "method")

_MACRO_HINTS = ("macro",)
_MEMBER_HINTS = ("member", "field")


def _is_member(kind):
    """判断诊断 kind 是否是成员/字段。

    Args:
        kind (str | None): 诊断里的 kind 描述。

    Returns:
        bool: 成员/字段返回 True。
    """
    if not kind:
        return False
    return any(hint in kind for hint in _MEMBER_HINTS)


def _is_macro(kind):
    """判断诊断 kind 是否是宏定义。

    Args:
        kind (str | None): 诊断里的 kind 描述。

    Returns:
        bool: 宏定义返回 True。
    """
    if not kind:
        return False
    return any(hint in kind for hint in _MACRO_HINTS)


def _is_callable(kind):
    """判断诊断 kind 是否是可调用实体（函数/方法）。

    Args:
        kind (str | None): 诊断里的 kind 描述。

    Returns:
        bool: 函数/方法类返回 True。
    """
    if not kind:
        return False
    return any(hint in kind for hint in _CALLABLE_HINTS)


class Plan(object):
    """一次改名的完整编辑计划。

    Attributes:
        edits (dict[str, list[Edit]]): 按文件分组的替换（文件为绝对路径）。
        renames (dict[str, str]): 全部标识符的旧名到新名。
        callable_renames (dict[str, str]): 函数/方法类的改名子集；限定名
            残留与编译修复只作用于它们，避免同名变量被误改。
        macro_renames (dict[str, str]): 宏定义的改名子集；宏是 token 级
            替换，残留扫描对它们做整词重写。
        member_renames (dict[str, str]): 成员/字段改名子集；编译器对成员
            访问的建议措辞不统一，修复阶段据此放宽匹配。
        finals (dict[str, set[str]]): 旧名到它可能的所有终名。同名成员和
            参数（如 ``key``）会映射到不同的终名，编译器建议指向哪一处就
            用哪一处。
        warnings (list[str]): 丢弃的越界/排除项说明。
        generated (int): 落在生成目录里被丢弃的替换数。
        outside (int): 因为声明在作用域外而整组丢弃的符号数。
        underscore (int): 因为旧名以下划线开头而整组丢弃的符号数。
        total (int): 有效替换数。
    """

    def __init__(self):
        """初始化空计划。"""
        self.edits = {}
        self.renames = {}
        self.callable_renames = {}
        self.macro_renames = {}
        self.member_renames = {}
        self.finals = {}
        self.skipped_names = set()
        #: 同名但终名不唯一的旧名：名称级映射（renames）对它们不可判定，
        #: 一旦判定冲突就永久排除，不能被后续同名替换重新加回。
        self._ambiguous = set()
        self.warnings = []
        self.generated = 0
        self.outside = 0
        self.underscore = 0
        self.total = 0


class Edit(object):
    """一条最终替换。

    Attributes:
        offset (int): 字节偏移。
        length (int): 字节长度。
        text (str): 终名。
        kind (str | None): 诊断 kind。
    """

    __slots__ = ("offset", "length", "text", "kind")

    def __init__(self, offset, length, text, kind):
        """初始化。

        Args:
            offset (int): 字节偏移。
            length (int): 字节长度。
            text (str): 终名。
            kind (str | None): 诊断 kind。
        """
        self.offset = offset
        self.length = length
        self.text = text
        self.kind = kind


def final_name(text, swaps):
    """把 clang-tidy 的替换文本换算成终名。

    ``swaps`` 按标记长度降序排列，先匹配更具体的标记（``Member`` 与
    ``MemberFunction`` 这种同前缀 kind 不会互相截断）。

    Args:
        text (str): clang-tidy 给出的替换文本。
        swaps (list[tuple[str, str, str]]): ``(kind, 旧前缀, 新前缀)``。

    Returns:
        str: 终名。

    Raises:
        StandardizeError: 替换文本带标记但没有匹配的 rename_swaps。
    """
    for kind, old_prefix, new_prefix in swaps:
        marker = marker_for(kind)
        combined = marker + old_prefix
        # 旧前缀为空时 combined 就是 marker，不能再截一次：否则每次重跑都会
        # 再叠一个新前缀，幂等检查永远不过。
        if old_prefix and text.startswith(combined):
            return new_prefix + text[len(combined):]
        if text.startswith(marker):
            name = text[len(marker):]
            # 名字本来就满足目标前缀（第二遍导出会走到这里）：保持原样，
            # 否则会叠成 t_t_amount，幂等检查永远过不了。
            if new_prefix and name.startswith(new_prefix):
                return name
            return new_prefix + name
    if MARKER in text:
        raise StandardizeError(
            "cannot derive the final name for {0!r}: no matching "
            "rename_swaps entry".format(text))
    return text


def _absolute_fix_path(path, scope, tu=None):
    """把 fix 里的路径解析成绝对路径。

    clang-tidy 的 ``FilePath`` 可能是相对拼写（``../data/Foo.cpp``），相对
    的是**产生该 fix 的 TU 的编译工作目录**（数据库条目的 ``directory``，
    qmake 工程里是 ``build/``），不是数据库目录本身。解析错了会把工程内的
    头文件判成"越界"，整组替换被丢，最后只剩一堆编译器报错。

    Args:
        path (str): fix 里的原始路径。
        scope (Scope): 作用域。
        tu (str | None): 产生该 fix 的翻译单元（绝对路径）。

    Returns:
        str: 绝对路径（未解析符号链接）。
    """
    if os.path.isabs(path):
        return os.path.abspath(path)
    base = None
    if tu:
        base = scope.tu_directories.get(os.path.realpath(tu))
    base = base or scope.database or scope.root
    return os.path.normpath(os.path.join(base, path))


def _scope_verdict(path, scope, cache=None):
    """判断被替换文件是否允许改写。

    Args:
        path (str): 已解析的绝对路径。
        scope (Scope): 作用域。
        cache (dict[str, str] | None): 按 realpath 缓存判定结果；同一
            文件会被多个 TU 的 fix 反复引用，缓存省掉重复的 realpath 与
            排除匹配。

    Returns:
        str: ``allow`` / ``generated`` / ``excluded`` / ``outside``。
    """
    key = os.path.realpath(path)
    if cache is not None and key in cache:
        return cache[key]
    # 按文件身份判断：大小写不敏感文件系统上 clang-tidy 报的拼写可能与
    # 发现阶段不同（同一文件），不能因此整组丢弃。
    if scope.contains(path):
        verdict = "allow"
    elif scope.generated(path):
        verdict = "generated"
    elif scope.excluded(path):
        verdict = "excluded"
    else:
        verdict = "outside"
    if cache is not None:
        cache[key] = verdict
    return verdict


def _fix_name(fix, absolute, read_original):
    """返回一条 fix 覆盖的原始名字；越界说明补丁与文件不配套。"""
    original = read_original(absolute)
    if fix.offset + fix.length > len(original):
        raise StandardizeError(
            "fix offset {0}+{1} is past the end of {2}".format(
                fix.offset, fix.length, absolute))
    return original[fix.offset:fix.offset + fix.length].decode(
        "utf-8", "replace")


def _merge_group(group, plan, scope, read_original, swaps, unique,
                 verdict_cache=None, canonical=None):
    """合并同一符号的一组 fix；组内任一前提不满足时整组丢弃。

    Args:
        group (list[RawFix]): 同一条诊断的替换。
        plan (Plan): 输出的编辑计划。
        scope (Scope): 改名作用域。
        read_original (callable): 读取原始文件字节。
        swaps (list[tuple[str, str, str]]): ``(kind, 旧前缀, 新前缀)``。
        unique (dict): 去重键到终名的映射（跨组合并）。
        verdict_cache (dict[str, str] | None): 按 realpath 缓存作用域判定。
        canonical (dict | None): 文件身份键到首次见到的路径拼写；编辑挂在该
            拼写上，渲染时用它读写文件。
    """
    resolved = [(fix, _absolute_fix_path(fix.path, scope, fix.tu))
                for fix in group]
    verdicts = [_scope_verdict(absolute, scope, verdict_cache)
                for _fix, absolute in resolved]
    if "outside" in verdicts:
        # 符号的某个声明/引用在作用域外（例如 #include "../external/
        # x.h"）：整组丢弃。只丢一部分会造出"声明没改、引用改了"的
        # 半截改名。
        plan.outside += 1
        return
    names = [_fix_name(fix, absolute, read_original)
             for fix, absolute in resolved]
    if any(item.startswith("_") for item in names):
        # clang-tidy 17 加前缀时会把名字开头的下划线当成旧前缀剥掉：
        # _groupInfo_vector 和 v_groupInfo_vector 会得到同一个终名。
        # 这类符号整组跳过，保持原名，避免改出重名。
        plan.underscore += 1
        # 这些符号按设计不改；重检要把它们排除，否则"0 违规"永远不成立。
        plan.skipped_names.update(names)
        return
    for (fix, absolute), verdict in zip(resolved, verdicts):
        if verdict == "generated":
            plan.generated += 1
            continue
        if verdict == "excluded":
            warning = ("skipped {0} (excluded by configuration); its "
                       "fixes were dropped, so the run may not compile"
                       .format(scope.display(absolute)))
            if warning not in plan.warnings:
                plan.warnings.append(warning)
            continue
        name = _fix_name(fix, absolute, read_original)
        final = final_name(fix.text, swaps)
        if final == name:
            continue
        # 去重键用文件身份而不是 realpath 字符串：大小写不敏感文件系统上
        # 同一文件可能带两种拼写（甚至硬链接），按字符串去重会把同一条编辑
        # 记两次、渲染两遍。编辑仍挂在第一次见到的具体路径拼写上，渲染时
        # 用它读写文件。
        identity = pathkey.file_key(absolute)
        key = (identity, fix.offset, fix.length)
        if key in unique:
            # 同一个声明会被多个 TU 各报一次；文本一致就是同一条编辑。
            if unique[key] != final:
                raise StandardizeError(
                    "conflicting renames for {0} at byte {1}: {2!r} vs "
                    "{3!r}".format(absolute, fix.offset, unique[key],
                                   final))
            continue
        unique[key] = final
        edit_path = canonical.setdefault(identity, os.path.realpath(absolute))
        plan.edits.setdefault(edit_path, []).append(
            Edit(fix.offset, fix.length, final, fix.kind))
        plan.total += 1
        plan.finals.setdefault(name, set()).add(final)
        if name not in plan._ambiguous:
            if name not in plan.renames:
                plan.renames[name] = final
            elif plan.renames[name] != final:
                # 同名不同 kind（成员 key 与参数 key）会有不同终名；
                # 名称级残留与修复不能再用单值映射。标记为不可判定后，后续
                # 同名替换**不能**把它重新加回单值映射。
                plan._ambiguous.add(name)
                plan.renames.pop(name, None)
                plan.callable_renames.pop(name, None)
        if _is_callable(fix.kind):
            plan.callable_renames[name] = final
        if _is_macro(fix.kind):
            plan.macro_renames[name] = final
        if _is_member(fix.kind):
            plan.member_renames[name] = final


def build_plan(raw_fixes, scope, read_original, swaps):
    """合并替换并检测冲突。

    Args:
        raw_fixes (list[RawFix]): 全部 TU 的替换。
        scope (Scope): 作用域。
        read_original (callable): 读取原始文件字节的函数。
        swaps (list[tuple[str, str, str]]): ``(kind, 旧前缀, 新前缀)``。

    Returns:
        Plan: 编辑计划。

    Raises:
        StandardizeError: 替换越界、同点冲突或区间重叠。
    """
    plan = Plan()
    unique = {}
    canonical = {}
    verdict_cache = {}
    groups = {}
    for fix in raw_fixes:
        if not fix.path or fix.offset < 0 or fix.length < 0:
            raise StandardizeError(
                "malformed fix from {0}: {1!r}".format(fix.tu, fix))
        groups.setdefault((fix.tu, fix.group), []).append(fix)

    for group in groups.values():
        _merge_group(group, plan, scope, read_original, swaps, unique,
                     verdict_cache, canonical)

    for path, edits in plan.edits.items():
        edits.sort(key=lambda item: item.offset)
        for previous, current in zip(edits, edits[1:]):
            if previous.offset + previous.length > current.offset:
                raise StandardizeError(
                    "overlapping renames in {0}: byte {1}+{2} and {3}+{4}"
                    .format(path, previous.offset, previous.length,
                            current.offset, current.length))
    return plan


# 函数式宏的判定必须按 C++ 规则：宏名与 ``(`` 之间不能有空白。
# ``#define VALUE (v_count)`` 是对象式宏（宏体是括号表达式），把里面的
# ``v_count`` 当宏参数跳过会漏改宏体。空白只在宏名与 ``(`` 之间有意义；
# ``#define F(a)`` 无空白才是函数式宏。
_DEFINE_RE = re.compile(
    r"^[ \t]*#[ \t]*define[ \t]+(?P<name>[A-Za-z_]\w*)"
    r"(?P<params>\((?P<list>[^)]*)\))?")


def _macro_parameters(line):
    """返回宏定义头里的参数名。

    Args:
        line (str): 掩码后的 ``#define`` 行。

    Returns:
        set[str]: 参数名集合；非函数式宏为空。
    """
    match = _DEFINE_RE.match(line)
    if match is None or match.group("list") is None:
        return set()
    return {item.strip() for item in match.group("list").split(",")
            if item.strip()}


def _replace_identifiers(text, masked, renames, skip):
    """在一条预处理行的掩码版本上做整词替换。

    Args:
        text (str): 原始行文本。
        masked (str): 等长掩码文本（注释与字符串已抹成空格）。
        renames (dict[str, str]): 旧名到新名。
        skip (set[str]): 不参与替换的名字（宏参数）。

    Returns:
        str: 改写后的行。
    """
    pieces = []
    last = 0
    for match in _IDENTIFIER_RE.finditer(masked):
        name = match.group(0)
        if name in skip:
            continue
        replacement = renames.get(name)
        if replacement is None or replacement == name:
            continue
        pieces.append(text[last:match.start()])
        pieces.append(replacement)
        last = match.end()
    if not pieces:
        return text
    pieces.append(text[last:])
    return "".join(pieces)


def _rewrite_preprocessor(text, renames):
    """把预处理指令里的标识符改到新名。

    clang-tidy 的 fix-it 无法写进宏展开：宏定义体里引用的函数/成员名、
    ``#ifdef`` / ``defined()`` / ``#if`` 里的宏名都不会被修。这些位置
    都是纯文本，按"旧名 → 新名"整词替换即可。

    三条约束：

    * 只处理 ``#`` 开头的行（含反斜杠续行），代码区由 clang-tidy 的
      fix-it 负责；
    * 跳过 ``#include``：``<...>`` 不是字符串字面量，掩码挡不住；
    * ``#define`` 体里跳过宏参数名：宏参数不是声明，改名会破坏参数绑定。

    Args:
        text (str): 文件文本。
        renames (dict[str, str]): 全部改名规则（含宏名与普通标识符）。

    Returns:
        str: 改写后的文本。
    """
    if not renames:
        return text
    masked = strip_cpp_literals(text)
    lines = text.splitlines(True)
    masked_lines = masked.splitlines(True)
    result = []
    in_define = False
    parameters = set()
    for index, line in enumerate(lines):
        masked_line = (masked_lines[index]
                       if index < len(masked_lines) else line)
        stripped = masked_line.lstrip()
        if not stripped.startswith("#"):
            if in_define:
                line = _replace_identifiers(
                    line, masked_line, renames, parameters)
                in_define = line.rstrip("\r\n").endswith("\\")
            result.append(line)
            continue
        directive = stripped[1:].lstrip()
        if directive.startswith("include"):
            in_define = False
            result.append(line)
            continue
        if directive.startswith("define"):
            parameters = _macro_parameters(masked_line)
            line = _replace_identifiers(
                line, masked_line, renames, parameters)
            in_define = line.rstrip("\r\n").endswith("\\")
            result.append(line)
            continue
        in_define = False
        result.append(_replace_identifiers(
            line, masked_line, renames, set()))
    return "".join(result)


def _rewrite_code(text, renames):
    """改写带限定符的旧名字（``Class::old_name``）。

    clang-tidy 的命名 fix-it 对"类外定义"有覆盖缺口：声明在头里被改掉
    之后，``QtDialogService::get_open_file_name(...)`` 这类定义体里的
    名字不会出现在 fix-it 里（实测），编译随即失败。这里只补一种形状：
    掩码后紧邻 ``::`` 的标识符，等价于"限定名中的最后一段"。

    不做无限定的文本替换：同一个旧名可能同时是某个局部 lambda / 变量的
    名字，按文本改会改坏（实测 ``add_item`` 方法改名会波及同名 lambda），
    这类缺口交给编译判卷的定点修复（见 driver）。

    Args:
        text (str): 文件文本。
        renames (dict[str, str]): 旧名到新名。

    Returns:
        str: 改写后的文本。
    """
    if not renames:
        return text
    masked = strip_cpp_literals(text)
    lines = text.splitlines(True)
    masked_lines = masked.splitlines(True)
    result = []
    for index, line in enumerate(lines):
        masked_line = (masked_lines[index]
                       if index < len(masked_lines) else line)
        if masked_line.lstrip().startswith("#"):
            result.append(line)
            continue
        pieces = []
        last = 0
        for match in _IDENTIFIER_RE.finditer(masked_line):
            name = match.group(0)
            replacement = renames.get(name)
            if replacement is None or replacement == name:
                continue
            if not masked_line[:match.start()].rstrip().endswith("::"):
                continue
            pieces.append(line[last:match.start()])
            pieces.append(replacement)
            last = match.end()
        if pieces:
            pieces.append(line[last:])
            line = "".join(pieces)
        result.append(line)
    return "".join(result)


def _property_arguments_end(text, index):
    """返回 ``Q_PROPERTY(...)`` 实参的结束偏移；没有括号时返回 None。

    ``Q_PROPERTY`` 的实参是 moc 的关键字语法（``READ``/``WRITE``/``NOTIFY``
    等），不是宏使用点；工程里恰好定义了同名宏时不能改，否则 moc 解析失败。
    """
    size = len(text)
    cursor = index
    while cursor < size and text[cursor] in " \t":
        cursor += 1
    if cursor >= size or text[cursor] != "(":
        return None
    depth = 0
    while cursor < size:
        current = text[cursor]
        if current == "(":
            depth += 1
        elif current == ")":
            depth -= 1
            if depth == 0:
                return cursor + 1
        cursor += 1
    return size


def _rename_macro_tokens(text, mapping):
    """按"宏改名"重写代码里的标识符 token。

    宏是 token 级替换，clang-tidy 对"定义在头文件、在别的 TU 里展开"的宏
    常常只报定义、不给展开点 fix-it（同一头文件在不同 TU 里表现不一致），
    只按 fix-it 改会留下"定义改了、使用没改"的半截状态。这里按 token 扫
    一遍：跳过字符串/字符字面量、C++ 原始字符串与注释，只替换宏的旧名字。

    字面量与注释的识别直接复用 :func:`cxx_tools.common.cpp.strip_cpp_literals`
    的掩码状态机：掩码文本与原文等长，注释/字符串/原始字符串被抹成空格，
    在掩码上找标识符既不会把 ``R"(...)"`` 的内容当成代码（它可能包含
    引号，简易状态机会提前结束），也不会漏掉普通字符串。

    ``Q_PROPERTY`` 的整段括号实参原样保留，理由见
    :func:`_property_arguments_end`。

    Args:
        text (str): 已应用偏移编辑后的文件文本。
        mapping (dict[str, str]): 宏旧名到新名。

    Returns:
        str: 改写后的文本。
    """
    if not mapping:
        return text
    masked = strip_cpp_literals(text)
    result = []
    last = 0
    index = 0
    size = len(masked)
    while index < size:
        match = _IDENTIFIER_RE.search(masked, index)
        if match is None:
            break
        word = match.group(0)
        if word == "Q_PROPERTY":
            cursor = _property_arguments_end(masked, match.end())
            if cursor is not None:
                index = cursor
                continue
        replacement = mapping.get(word)
        if replacement is not None and replacement != word:
            result.append(text[last:match.start()])
            result.append(replacement)
            last = match.end()
        index = match.end()
    if not result:
        return text
    result.append(text[last:])
    return "".join(result)


def render(original, edits, renames, callable_renames=None,
           macro_renames=None):
    """把编辑计划渲染到原始内容。

    Args:
        original (bytes): 原始文件字节。
        edits (list[Edit]): 该文件的替换，必须已按偏移升序。
        renames (dict[str, str]): 全部改名规则（预处理残留扫描用）。
        callable_renames (dict[str, str] | None): 函数/方法改名子集（限定名
            残留扫描用）；None 表示空。
        macro_renames (dict[str, str] | None): 宏改名子集（token 级残留
            扫描用）；None 表示空。

    Returns:
        bytes: 渲染后的内容。

    Raises:
        StandardizeError: 文件不是合法 UTF-8（改名需要按文本处理预处理指令）。
    """
    data = bytearray(original)
    for edit in sorted(edits, key=lambda item: item.offset, reverse=True):
        data[edit.offset:edit.offset + edit.length] = edit.text.encode("utf-8")
    rendered = bytes(data)
    if not renames and not macro_renames:
        return rendered
    try:
        text = rendered.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StandardizeError(
            "cannot rewrite preprocessor directives: file is not valid "
            "UTF-8: {0}".format(exc))
    text = _rewrite_preprocessor(text, renames)
    text = _rewrite_code(text, callable_renames or {})
    text = _rename_macro_tokens(text, macro_renames or {})
    return text.encode("utf-8")
