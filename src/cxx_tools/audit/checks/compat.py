# -*- coding: utf-8 -*-
"""基于文本和花括号结构的兼容性规则检查。"""

from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
import re

from ..types import CheckResult
from ..config.model import Config
from ..config.validate import check_write_file
from ...common.paths import display_path, ensure_dir
from ..report import error_result
from ..rules import COMPAT_RULES
from ...common.cpp import strip_cpp_literals
from ..sources import iter_sources


@dataclass
class Finding:
    """单条兼容性违规。

    Attributes:
        rule (str): 规则名。
        path (Path): 源文件路径。
        line (int): 行号；0 表示配置级问题。
        column (int): 列号。
        message (str): 说明。
    """

    rule: str
    path: Path
    line: int
    column: int
    message: str


STD_CONCURRENCY = re.compile(
    r"\bstd::(?:thread|this_thread|mutex|recursive_mutex|timed_mutex|"
    r"recursive_timed_mutex|shared_mutex|shared_timed_mutex|"
    r"condition_variable(?:_any)?|atomic|future|promise|async|"
    r"packaged_task|chrono|semaphore|once_flag|call_once|latch|barrier)\b"
)
STD_HEADERS = re.compile(
    r"#\s*include\s*<(thread|mutex|atomic|condition_variable|future|chrono|"
    r"shared_mutex|semaphore|latch|barrier)>"
)
ENUM_CLASS = re.compile(r"\benum\s+(class|struct)\b")
# lambda 捕获列表前可以出现的关键字：它们后面是表达式位置（return []{...};
# throw []{...}; 等），不能按"前面是标识符就是下标"排斥。new/delete 不在此列：
# 它们只出现在 `operator new[]` 这类声明里，`[` 后也不会跟 `(`/`{`。
_LAMBDA_PRECEDING_KEYWORDS = frozenset((
    "return", "co_return", "throw", "co_yield"))
MOVE = re.compile(r"\bstd::(move|forward)\s*\(")
# 类型 token 限定在"看起来确实是类型"的形态：内建类型、限定名
# （std::string）、模板实例（vector<int>）或首字母大写的类型名。
# 不能把任意标识符都当类型：`a && b` 是短路逻辑，不是右值引用。
_TYPE_TOKEN = (
    r"(?:auto|bool|char|short|int|long|float|double|unsigned|signed|void|"
    r"(?:struct|class|enum)\s+[A-Za-z_]\w*|"
    r"[A-Z]\w*|"
    r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+|"
    r"[A-Za-z_]\w*<[^;{}]*>)"
)
RVALUE_REF = re.compile(
    r"\b(?:const\s+)?" + _TYPE_TOKEN + r"\s*&&\s*[A-Za-z_]\w*")
CXX11_PATTERNS = [
    (re.compile(r"\bnullptr\b"), "nullptr"),
    (re.compile(r"\bconstexpr\b"), "constexpr"),
    (re.compile(r"\bnoexcept\b"), "noexcept"),
    # 只认函数声明结尾的 override：C++98 里 override 可以是普通标识符
    # （变量/字段名），裸词匹配会误报。
    (re.compile(r"\)\s*(?:(?:const|volatile|noexcept|&&|&)\s*)*override\b"),
     "override"),
    # final 是类头修饰符（class Foo final / struct Foo final : Base），
    # C++98 代码里 final 同样可以是标识符。
    (re.compile(r"\b(?:class|struct)\s+[A-Za-z_]\w*\s+final\b"), "final"),
    (re.compile(r"=\s*delete\b"), "= delete"),
    (re.compile(r"=\s*default\b"), "= default"),
    (re.compile(r"\bdecltype\s*\("), "decltype"),
    (re.compile(r"\busing\s+[A-Za-z_]\w*\s*="), "using 类型别名"),
    # 常见 C++11 设施：关键字/语法形式没有歧义或歧义很小，按词边界/函数式
    # 语法识别；C++98 里恰好同名的标识符极少，作为兼容性扫描接受这种启发式。
    # 范围 for 不能用一个 ``[^;()]*`` 正则：范围表达式里几乎总有函数调用
    # （``for (auto x : make())``），括号会让正则漏报；见
    # :func:`_range_for_positions`。
    (re.compile(r"\bstatic_assert\s*\("), "static_assert"),
    (re.compile(r"\bthread_local\b"), "thread_local"),
    (re.compile(r"\balignas\s*\("), "alignas"),
    (re.compile(r"\balignof\s*\("), "alignof"),
    (re.compile(r"\bchar16_t\b"), "char16_t"),
    (re.compile(r"\bchar32_t\b"), "char32_t"),
    (re.compile(r"\[\[[A-Za-z_]"), "C++ 属性"),
    (re.compile(r"\bstd::(unique_ptr|shared_ptr|weak_ptr|function|array|unordered_map|unordered_set|to_string)\b"),
     "C++11 标准库设施"),
]

CLASS_KEYWORD = re.compile(r"\b(class|struct|union)\b")


def _line_starts(text: str) -> list[int]:
    """返回每行行首的字符偏移（第 1 行为 0）。

    行号换算只依赖这张表：单个文件构建一次后，每条命中用二分查找定位，
    整体 O(n + k)。旧实现对每条命中 ``text.count("\n", 0, pos)``，单文件
    大量命中时退化为 O(k×n)。

    Args:
        text (str): 源码文本。

    Returns:
        list[int]: 行首偏移列表（升序，首元素为 0）。
    """
    starts = [0]
    index = text.find("\n")
    while index >= 0:
        starts.append(index + 1)
        index = text.find("\n", index + 1)
    return starts


def _line_col(text: str, pos: int,
              starts: list[int] | None = None) -> tuple[int, int]:
    """把字符偏移转换为 1 起始的行列号。

    Args:
        text (str): 源码文本。
        pos (int): 字符偏移。
        starts (list[int] | None): :func:`_line_starts` 预计算的行首偏移；
            None 时临时构建一次（单个文件多条命中时不要这样调用）。

    Returns:
        tuple[int, int]: ``(行号, 列号)``，均从 1 开始。
    """
    if starts is None:
        starts = _line_starts(text)
    line = bisect_right(starts, pos)
    last = starts[line - 1] - 1
    return line, pos - last


def _is_identifier_char(char: str) -> bool:
    """判断字符是否可作为 C++ 标识符的一部分。"""
    return char.isalnum() or char == "_"


def _skip_space(text: str, index: int) -> int:
    """跳过空白，返回下一个非空白字符的位置。"""
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _keyword_is_preceded_by_enum(text: str, start: int) -> bool:
    """判断 class/struct 关键字前紧挨着的是否是 ``enum``。

    ``enum class`` / ``enum struct`` 是枚举，不是类定义；把它们当成嵌套类会
    误报 nested_class。

    Args:
        text (str): 已剥离注释/字面量的源码。
        start (int): class/struct 关键字起始位置。

    Returns:
        bool: 前面是 ``enum`` 时返回 True。
    """
    index = start - 1
    while index >= 0 and text[index].isspace():
        index -= 1
    end = index + 1
    while index >= 0 and _is_identifier_char(text[index]):
        index -= 1
    return text[index + 1:end] == "enum"


def _skip_balanced(text: str, index: int, opening: str,
                   closing: str) -> int:
    """跳过从 ``index`` 处开括号起的配对括号，返回配对之后的位置。"""
    depth = 0
    while index < len(text):
        char = text[index]
        if char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return len(text)


def _skip_template_arguments(text: str, index: int) -> int:
    """跳过从 ``index`` 处 ``<`` 起的模板实参列表。"""
    depth = 0
    while index < len(text):
        char = text[index]
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
            if depth == 0:
                return index + 1
        elif char in "([{":
            index = _skip_balanced(
                text, index, char, {"(": ")", "[": "]", "{": "}"}[char])
            continue
        index += 1
    return len(text)


def _class_definition(text: str, index: int) -> tuple[int, str] | None:
    """从 class/struct/union 关键字之后解析类型定义。

    类名之前可能还有导出宏（``Q_CORE_EXPORT``）、属性（``[[nodiscard]]``、
    ``alignas(...)``、``__attribute__((...))``、``__declspec(...)``）等 token；
    类名之后可能有 ``final``、模板特化实参（``Outer<int>``）和基类列表。逐个
    token 判断而不是用一个吞掉整段文本的正则，模板参数里的 class 才不会把
    后面真正类的花括号算到自己头上。

    Args:
        text (str): 已剥离注释/字面量的源码。
        index (int): class/struct 关键字之后的位置。

    Returns:
        tuple[int, str] | None: 类体左花括号位置与类名（匿名类为
        ``<anonymous>``）；不是类定义时返回 None。
    """
    name = None
    while index < len(text):
        index = _skip_space(text, index)
        if index >= len(text):
            return None
        char = text[index]
        if text.startswith("[[", index):
            # C++ 属性：[[nodiscard]]、[[gnu::visibility("default")]] 等
            index = _skip_balanced(text, index, "[", "]")
            continue
        if char.isalpha() or char == "_":
            end = index
            while end < len(text) and _is_identifier_char(text[end]):
                end += 1
            word = text[index:end]
            index = _skip_space(text, end)
            if index < len(text) and text[index] == "(":
                # 函数式宏/属性：alignas(16)、__attribute__((packed))、
                # __declspec(dllexport) 等；导出宏也可能写成 FOO(bar)。
                index = _skip_balanced(text, index, "(", ")")
                continue
            if word == "final" and name is not None:
                # class Foo final : public Base
                continue
            name = word
            continue
        if char == "<" and name is not None:
            # 类模板显式/偏特化：class Outer<int>、class Outer<T*>
            index = _skip_template_arguments(text, index)
            continue
        if char == "{":
            return index, name or "<anonymous>"
        if char == ":":
            if name is not None and text.startswith("::", index):
                # 限定名（类外定义）：class Outer<int>::Nested {...}
                index = _skip_space(text, index + 2)
                continue
            # 基类列表：跳到类体左花括号，没有则说明不是定义。匿名类也可以
            # 带基类（struct : Base { ... }），名字记为 <anonymous>。
            while index < len(text) and text[index] not in "{;":
                index += 1
            if index < len(text) and text[index] == "{":
                return index, name or "<anonymous>"
            return None
        return None
    return None


def _class_ranges(text: str) -> list[tuple[int, int, int, str, str]]:
    """返回所有 class/struct/union 类型定义的范围。

    ``union`` 也作为**类型作用域**参与嵌套判定（union 体里直接定义的
    class/struct 属于嵌套类型），但 :func:`_nested_class_findings` 只对
    class/struct 本身报 nested_class。

    Args:
        text (str): 已剥离注释/字面量的源码。

    Returns:
        list[tuple[int, int, int, str, str]]: ``(关键字位置, 左花括号,
        右花括号, 类型名, 关键字)`` 列表，按出现顺序排列。
    """
    ranges: list[tuple[int, int, int, str, str]] = []
    for match in CLASS_KEYWORD.finditer(text):
        if _keyword_is_preceded_by_enum(text, match.start()):
            continue
        definition = _class_definition(text, match.end())
        if definition is None:
            continue
        open_pos, name = definition
        close_end = _skip_balanced(text, open_pos, "{", "}")
        close_pos = close_end - 1
        # _skip_balanced 对未闭合的花括号返回文本末尾，而不是 -1；只有区间内
        # 左右花括号数量相等时末尾那个 '}' 才是真正的配对。
        if close_end == len(text) and (
                text[open_pos:close_end].count("{")
                != text[open_pos:close_end].count("}")):
            continue
        if close_pos < 0:
            continue
        ranges.append((match.start(), open_pos, close_pos, name,
                       match.group(1)))
    return ranges


def _brace_depth(text: str, begin: int, end: int) -> int:
    """返回 ``text[begin:end]`` 里未配对左花括号的层数。

    只用于"这个类型定义是不是外层类型的直接成员"：区间内出现成员函数体、
    lambda 体、局部作用域等花括号时深度大于 0，内层类型就是局部类而不是
    嵌套类。区间内闭合的嵌套作用域会互相抵消，不影响结果。

    Args:
        text (str): 已剥离注释/字面量的源码。
        begin (int): 区间起点（含）。
        end (int): 区间终点（不含）。

    Returns:
        int: 当前嵌套层数（0 表示直接位于区间起点所在作用域）。
    """
    return text.count("{", begin, end) - text.count("}", begin, end)


def _nested_class_findings(path: Path, text: str,
                           starts: list[int] | None = None) -> list[Finding]:
    """通过花括号范围查找嵌套类/结构体。

    Args:
        path (Path): 源文件路径。
        text (str): 已剥离注释/字面量的源码。
        starts (list[int] | None): 预计算的行首偏移；None 时临时构建。

    Returns:
        list[Finding]: 嵌套类命中列表。
    """
    ranges = _class_ranges(text)
    findings: list[Finding] = []
    for start, _open_pos, _end, name, kind in ranges:
        if kind == "union":
            # 规则名是 nested_class：union 只作为作用域参与判定，自身不是
            # "类/结构体"。
            continue
        outer = None
        for o_start, o_open, o_end, o_name, _o_kind in ranges:
            if o_start < start < o_end and o_start != start:
                if outer is None or o_open > outer[0]:
                    outer = (o_open, o_name)
        if outer is None:
            continue
        outer_open, outer_name = outer
        # 只报"类作用域的直接成员"：外层类型体左花括号到内层关键字之间若
        # 还有未配对的花括号（成员函数体/lambda/局部作用域），内层类型就是
        # 局部类——C++98 合法，不是 nested_class。
        if _brace_depth(text, outer_open + 1, start) != 0:
            continue
        line, col = _line_col(text, start, starts)
        findings.append(Finding("nested_class", path, line, col,
                                f"{name} 定义在 {outer_name} 内部"))
    return findings


def _iter_regex(text: str, regex: re.Pattern[str]) -> list[int]:
    """返回正则所有匹配的起始位置。"""
    return [m.start() for m in regex.finditer(text)]


def _skip_bracket_group(text: str, start: int) -> int:
    """返回从 ``start`` 处 ``[`` 起配对 ``]`` 之后的位置（支持嵌套）。

    捕获列表初始化器里可能有下标表达式（``[x = arr[0]]``），按配对扫描而
    不是 ``[^]]*`` 正则，避免在第一个 ``]`` 处截断。

    Args:
        text (str): 已剥离注释/字面量的源码。
        start (int): ``[`` 的下标。

    Returns:
        int: 配对 ``]`` 之后的位置；未配对时返回文本末尾。
    """
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return len(text)


def _lambda_context_ok(text: str, start: int) -> bool:
    """判断 ``start`` 处的 ``[...]`` 是否可能出现在表达式位置。

    区分 lambda 捕获列表与数组/映射下标：

    * ``handlers[i](42)``、``table[idx] (arg)``、``arr[i][j](...)`` 的 ``[``
      前面是标识符或 ``]``/``)``，是下标表达式，不是 lambda；
    * ``= []{}``、``return []{}``、``(..., []{}, ...)`` 的 ``[`` 前面是运算
      符、分隔符或 ``return`` 等关键字，是表达式起始位置；
    * ``operator[](...)`` 是下标运算符重载，C++98 合法，单独排除。

    Args:
        text (str): 已剥离注释/字面量的源码。
        start (int): ``[`` 的下标。

    Returns:
        bool: 可能位于表达式位置时返回 True。
    """
    index = start - 1
    while index >= 0 and text[index].isspace():
        index -= 1
    if index < 0:
        return True
    char = text[index]
    if _is_identifier_char(char):
        word_end = index + 1
        while index >= 0 and _is_identifier_char(text[index]):
            index -= 1
        word = text[index + 1:word_end]
        # operator[] 的重载声明：[](...)，不是 lambda。
        if word == "operator":
            return False
        return word in _LAMBDA_PRECEDING_KEYWORDS
    # 下标表达式后面跟调用（handlers[i](42)、table[idx] (arg)）不是 lambda。
    return char not in ")]"


def _lambda_positions(text: str) -> list[int]:
    """返回 lambda 捕获列表的起始位置。

    同时覆盖带参数表（``[](int x){...}``）与省略参数表的写法
    （``[]{...}``、``[&]{...}``）：按配对 ``[]`` 扫描后，只要后面是 ``(``
    或 ``{`` 且处于表达式位置就是 lambda。C++ 属性（``[[nodiscard]]``）
    不是捕获列表，显式跳过。

    Args:
        text (str): 已剥离注释/字面量的源码。

    Returns:
        list[int]: lambda 起始位置。
    """
    positions: list[int] = []
    index = 0
    length = len(text)
    while index < length:
        start = text.find("[", index)
        if start < 0:
            break
        if text.startswith("[[", start):
            # C++11 属性（[[nodiscard]]、[[deprecated]] 等）不是 lambda；
            # 跳到属性结束的 ]] 之后继续扫描。
            index = _skip_bracket_group(text, start)
            continue
        end = _skip_bracket_group(text, start)
        if end <= start:
            break
        following = _skip_space(text, end)
        if (following < length and text[following] in "({"
                and _lambda_context_ok(text, start)):
            positions.append(start)
        index = end
    return positions


def _has_variadic_pack(text: str, open_pos: int, end: int) -> bool:
    """判断模板参数列表的顶层是否存在 ``...`` 参数包。

    只统计顶层（外层 ``<`` 内部第一层）的 ``...``，避免把嵌套模板参数列表
    （如 ``template <template <class...> class C>``）误判成变参模板。

    Args:
        text (str): 已剥离注释/字面量的源码。
        open_pos (int): 外层 ``<`` 的下标。
        end (int): 外层 ``>`` 之后的位置。

    Returns:
        bool: 顶层存在 ``...`` 时返回 True。
    """
    depth = 0
    index = open_pos
    while index < end:
        char = text[index]
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
        elif char == "." and depth == 1 and text.startswith("...", index):
            return True
        elif char in "([{":
            index = _skip_balanced(
                text, index, char, {"(": ")", "[": "]", "{": "}"}[char])
            continue
        index += 1
    return False


def _variadic_template_positions(text: str) -> list[int]:
    """返回变参模板（参数列表里含顶层 ``...``）的起始位置。

    模板参数列表里可能有嵌套的 ``<>``（``template <typename> class C``），
    单个正则的 ``[^>]*`` 会在第一个 ``>`` 处截断而漏报；这里按配对的尖括号
    扫描参数列表。

    Args:
        text (str): 已剥离注释/字面量的源码。

    Returns:
        list[int]: ``template`` 关键字位置。
    """
    positions: list[int] = []
    covered_until = 0
    for match in re.finditer(r"\btemplate\s*<", text):
        if match.start() < covered_until:
            # 嵌套模板参数列表里的 template（如
            # template <template <class...> class C>）不是独立的模板声明，
            # 其参数包属于内层，跳过以免把外层普通模板误报成变参模板。
            continue
        open_pos = match.end() - 1
        end = _skip_template_arguments(text, open_pos)
        if end <= open_pos:
            continue
        covered_until = max(covered_until, end)
        if _has_variadic_pack(text, open_pos, end):
            positions.append(match.start())
    return positions


_RANGE_FOR_HEADER = re.compile(r"\bfor\s*\(")


def _balanced_end(text: str, open_pos: int) -> int:
    """返回从 ``open_pos`` 处开括号起的配对括号之后的位置。

    与 :func:`_skip_balanced` 不同，这里同时跟踪 ``()``/``[]``/``{}``：
    for 头里可以有函数调用、下标和花括号初始化，只按一种括号配对会在第一个
    内层右括号处提前结束。

    Args:
        text (str): 已剥离注释/字面量的源码。
        open_pos (int): 开括号下标。

    Returns:
        int: 配对右括号之后的位置；未配对时返回文本末尾。
    """
    depth = 0
    index = open_pos
    while index < len(text):
        char = text[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return len(text)


def _has_range_colon(header: str) -> bool:
    """判断 for 头里是否有范围 for 的顶层冒号。

    范围 for 的判据是"顶层（不在任何括号里）的 ``:`` 且不是 ``::`` 的一
    部分、也不是三元运算符的冒号"。三元运算符的冒号前面必有同层 ``?``，按
    出现顺序配对即可；``for (int i = a ? b : c; ...)`` 因此不会被误报。
    类型限定名里的 ``::`` 整体跳过。

    Args:
        header (str): 去掉外层括号后的 for 头文本。

    Returns:
        bool: 是范围 for 时返回 True。
    """
    depth = 0
    ternary = 0
    index = 0
    while index < len(header):
        char = header[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth == 0:
            if char == "?":
                ternary += 1
            elif char == ":":
                if index + 1 < len(header) and header[index + 1] == ":":
                    # 限定名 A::B：两个冒号都不是范围冒号。
                    index += 2
                    continue
                if index > 0 and header[index - 1] == ":":
                    # ``:::`` 之类的残段：不把第二个冒号当范围冒号。
                    index += 1
                    continue
                if ternary:
                    ternary -= 1
                else:
                    return True
        index += 1
    return False


def _range_for_positions(text: str) -> list[int]:
    """返回范围 for 循环的起始位置。

    旧实现用正则 ``for\\s*\\([^;()]*:[^;()]*\\)``：范围表达式里出现函数调用
    （``for (auto x : make())``、``for (auto x : ns::make())``）时因为括号
    被排除而漏报；这里按配对括号扫描 for 头，再在顶层找范围冒号，覆盖
    函数调用、下标、花括号初始化与嵌套括号。

    Args:
        text (str): 已剥离注释/字面量的源码。

    Returns:
        list[int]: ``for`` 关键字起始位置。
    """
    positions: list[int] = []
    for match in _RANGE_FOR_HEADER.finditer(text):
        open_pos = match.end() - 1
        end = _balanced_end(text, open_pos)
        if end <= open_pos + 1:
            continue
        if _has_range_colon(text[open_pos + 1:end - 1]):
            positions.append(match.start())
    return positions


def check_file(path: Path, rules: list[str]) -> list[Finding]:
    """对单个文件执行启用的兼容性规则。

    Args:
        path (Path): 源文件路径。
        rules (list[str]): 启用的规则名。

    Returns:
        list[Finding]: 命中的违规列表。
    """
    raw = path.read_text(encoding="utf-8", errors="ignore")
    text = strip_cpp_literals(raw)
    # 行首偏移只算一次，后面每条命中 O(log 行数) 换算行列号。
    starts = _line_starts(text)
    findings: list[Finding] = []

    def _add(rule: str, pos: int, msg: str | None = None) -> None:
        """向当前文件的违规列表添加一条记录。"""
        if rule not in rules:
            return
        line, col = _line_col(text, pos, starts)
        findings.append(Finding(rule, path, line, col, msg or COMPAT_RULES[rule]))

    if "enum_class" in rules:
        for pos in _iter_regex(text, ENUM_CLASS):
            _add("enum_class", pos)
    if "lambda" in rules:
        for pos in _lambda_positions(text):
            _add("lambda", pos)
    if "move" in rules:
        for pos in _iter_regex(text, MOVE):
            _add("move", pos)
    if "variadic_template" in rules:
        for pos in _variadic_template_positions(text):
            _add("variadic_template", pos)
    if "std_concurrency" in rules:
        for pos in _iter_regex(text, STD_CONCURRENCY):
            _add("std_concurrency", pos)
        for pos in _iter_regex(text, STD_HEADERS):
            _add("std_concurrency", pos, "禁止 std 并发/时间头文件")
    if "rvalue_ref" in rules:
        # Conservative: type-like token followed by && and an identifier.
        for m in RVALUE_REF.finditer(text):
            _add("rvalue_ref", m.start(), "疑似右值引用，需人工确认（可能是逻辑 &&）")
    if "cxx11" in rules:
        for regex, label in CXX11_PATTERNS:
            for pos in _iter_regex(text, regex):
                _add("cxx11", pos, f"{COMPAT_RULES['cxx11']}: {label}")
        # 范围 for 需要按配对括号扫描（范围表达式里可以有函数调用），不能用
        # 单条正则表达；单独取位置后与其它 C++11 设施同样记录。
        for pos in _range_for_positions(text):
            _add("cxx11", pos, f"{COMPAT_RULES['cxx11']}: 范围 for")

    if "nested_class" in rules:
        findings.extend(_nested_class_findings(path, text, starts))
    return findings


def run_compat(cfg: Config) -> CheckResult:
    """扫描项目并生成 compat.txt 报告。

    Args:
        cfg: 完整配置对象。

    Returns:
        CheckResult: 检查结果。没有命中即为通过。
    """
    root = cfg.project.root
    # 运行期二次防御：报告路径必须仍在项目根内且不覆盖源码（与预检同一
    # 实现）。绕过预检直接调用检查时也不能越界写/覆盖源码。
    check_write_file(root, cfg.compat.report, "compat.report",
                     cfg.reports.dir)
    requested = cfg.compat.rules
    rules = [r for r in requested if r in COMPAT_RULES]
    unknown = [r for r in requested if r not in COMPAT_RULES]
    if not rules and not unknown:
        # 没有任何规则等于什么都没查。静默报通过就是假通过（与“没有源文件”
        # 同类）。
        return error_result(
            cfg.compat.report, "compat", "兼容性检查",
            "没有启用任何兼容性规则；请检查 compat.rules")
    files = iter_sources(root, cfg.project.sources, cfg.project.excludes)
    if not files:
        return error_result(
            cfg.compat.report, "compat", "兼容性检查",
            "没有找到 C/C++ 源文件；请检查 project.sources 与 excludes")
    findings: list[Finding] = []
    for path in files:
        try:
            findings.extend(check_file(path, rules))
        except OSError as exc:
            findings.append(Finding(
                "io", path, 0, 0, "读取失败: {0}".format(exc)))
    if unknown:
        # 解析器会拒绝未知规则；保留这条防御，供绕过解析器构造配置的
        # 调用方使用，避免未知规则被静默忽略。
        findings.append(Finding(
            "config", cfg.config_path, 0, 0, "未知规则: " + ", ".join(unknown)))
    findings.sort(key=lambda f: (str(f.path), f.line, f.column, f.rule))
    report = cfg.compat.report
    ensure_dir(report.parent)
    with report.open("w", encoding="utf-8") as fh:
        fh.write("# 兼容性检查\n")
        fh.write(f"# 文件: {len(files)}  规则: {', '.join(rules)}\n\n")
        if not findings:
            fh.write("无违规。\n")
        for f in findings:
            fh.write(f"{display_path(f.path, root)}:{f.line}:{f.column}: [{f.rule}] {f.message}\n")
    return CheckResult("compat", report, not findings,
                       f"{len(findings)} 条命中")
