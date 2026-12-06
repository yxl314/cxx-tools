# -*- coding: utf-8 -*-
"""按项目约定重排 C++ 头文件中的类成员区。

顺序:
    Q_OBJECT / Q_PROPERTY / Q_CLASSINFO 等 Qt 宏
    public:              公有成员函数/类型
    public Q_SLOTS:      公有槽（如果有）
    Q_SIGNALS:           信号（如果有，信号只能公开）
    public:              公有成员变量
    protected:           保护成员函数/类型
    protected Q_SLOTS:   保护槽（如果有）
    protected:           保护成员变量
    private:             私有成员函数/类型
    private Q_SLOTS:     私有槽（如果有）
    private:             私有成员变量

格式:
    同一访问区内相邻声明/注释之间不额外插空行；
    进入新的访问区（public/Q_SIGNALS/protected/private 等）前保留一个空行。

安全边界:
    - 只处理 .h/.hpp 中最外层 class/struct 的顶层成员；自由函数、命名空间
      级声明、.cpp、嵌套类的内部布局都不重排。
    - 类体内含 #if / #ifdef / #ifndef / #elif / #else / #endif 等条件编译
      指令时，整个类保持原样，避免破坏 moc 与编译器看到的成员集合。
    - 会移动数据成员声明，可能改变类布局/ABI；公共库头文件启用前必须人工
      确认，不能假设所有 class 都可安全重排。
    - 使用正则和文本启发式，不保证复杂模板、属性、宏、函数指针、lambda
      初始化器或非标准声明的分类完全正确。
    - 独立宏按结构判定而不是按宏名（见 ``is_standalone_macro``）：宏名之后
      仍有声明内容的（``Q_INVOKABLE void foo();``）按声明整体移动，即使被
      clang-format 折成多行（``Q_INVOKABLE void`` 后换行接函数名）也不会丢
      返回类型；宏名后为空或紧跟括号参数的（``Q_OBJECT``、``Q_PROPERTY(...)``）
      才是独立宏。
    - 注释会随声明单元移动，但本步骤不负责注释对齐；对齐由 align_comments
      在重排之后完成。

这是 cxx-standardize 流水线中的头文件内部步骤（由
``[standardize].header_steps = true`` 显式开启，不是可配置插件），
只做纯文本变换：输入头文件文本，输出重排后的文本；文件发现、check/apply
和暂存由 standardize 流水线负责。
"""

import re
from bisect import bisect_left
from collections import Counter

from cxx_tools.common.cpp import strip_cpp_literals

from ._text import (apply_preserving_newlines, block_comment_stats,
                    block_comment_texts, in_template_parameter_list,
                    line_states, strip_line_comment)

# ---------------------------------------------------------------------------
# 文本工具
# ---------------------------------------------------------------------------

def line_offsets(text):
    """返回每一行起始位置的偏移量。

    Args:
        text (str): 原始文本。

    Returns:
        list[int]: 行首偏移列表。
    """
    offsets = [0]
    for m in re.finditer("\n", text):
        offsets.append(m.end())
    return offsets

def brace_delta(code):
    """返回代码的花括号净增量。

    Args:
        code (str): 已屏蔽注释/字符串的代码。

    Returns:
        int: ``{`` 数量减 ``}`` 数量。
    """
    return code.count("{") - code.count("}")

def is_comment_start(line):
    """判断一行是否以注释起始。

    Args:
        line (str): 单行文本。

    Returns:
        bool: 去掉前导空白后以注释标记开头时返回 True。
    """
    return line.lstrip().startswith(("//", "///", "//!", "/*", "*"))

CONDITIONAL_RE = re.compile(r'^\s*#\s*(?:if|ifdef|ifndef|elif|else|endif)\b')

def has_conditional_directive(body):
    """类体内是否存在条件编译指令（忽略注释和字符串中的内容）。"""
    masked = strip_cpp_literals(body)
    return any(CONDITIONAL_RE.match(line) for line in masked.splitlines())

# ---------------------------------------------------------------------------
# 类定义查找
# ---------------------------------------------------------------------------

CLASS_RE = re.compile(r'\b(class|struct)\s+([A-Za-z_]\w*)')


def _scope_events(masked):
    """一次扫描建立"位置 → 嵌套作用域计数"查询表。

    只区分 ``namespace`` 与非 namespace 的 ``{``（class/struct 体、
    函数体、其它块）；用于拒绝函数体/局部块里的伪类定义，以及嵌套类。

    为每个候选类各扫一遍前缀是 O(类数 × 文件长度)，大生成头文件（上千个
    顶层类）会退化成二次复杂度（二轮 H2S-03：1 MB/1000 类 17.8 s）。这里
    扫一次，返回按位置排序的 ``(花括号位置, 处理后的嵌套计数)``，任意位置
    之前是否有 function/block/type 用二分查询。

    Args:
        masked (str): 已屏蔽注释/字符串的文本。

    Returns:
        tuple[list[int], list[int]]: 花括号位置（升序）与处理该花括号后的
        嵌套作用域计数。
    """
    positions = []
    counts = []
    stack = []
    nested = 0
    last = 0
    for index, char in enumerate(masked):
        if char == "{":
            prefix = masked[last:index]
            if re.search(r'\b(?:class|struct)\b', prefix):
                kind = "type"
            elif re.search(r'\bnamespace\b', prefix):
                kind = "namespace"
            elif "(" in prefix:
                kind = "function"
            else:
                kind = "block"
            stack.append(kind)
            if kind != "namespace":
                nested += 1
            positions.append(index)
            counts.append(nested)
            last = index + 1
        elif char == "}":
            if stack:
                if stack.pop() != "namespace":
                    nested -= 1
            positions.append(index)
            counts.append(nested)
            last = index + 1
        elif char == ";":
            last = index + 1
    return positions, counts


def _in_nested_scope(positions, counts, position):
    """返回 position 之前的作用域栈里是否有 function/block/type。

    Args:
        positions (list[int]): :func:`_scope_events` 返回的花括号位置。
        counts (list[int]): 与 positions 对应的嵌套计数。
        position (int): 待判断的字符偏移。

    Returns:
        bool: 位于函数体/局部块/类体内时返回 True。
    """
    index = bisect_left(positions, position)
    return index > 0 and counts[index - 1] > 0


def find_classes(text):
    """返回 [(start,end,kind)]：只处理类体外层，嵌套类不单独处理。"""
    masked = strip_cpp_literals(text)
    scope_positions, scope_counts = _scope_events(masked)
    candidates = []
    for m in CLASS_RE.finditer(masked):
        kind = m.group(1)
        # 排除 friend class / enum class / template<class T>
        prefix = masked[max(0, m.start() - 40):m.start()]
        before = re.search(r'(\w+)\s*$', prefix)
        if before and before.group(1) in ("friend", "enum"):
            continue
        if prefix.rstrip().endswith("<"):
            continue
        if in_template_parameter_list(masked, m.start()):
            continue
        # 找类体左花括号；中间出现分号说明是前向声明
        j = m.end()
        while j < len(masked) and masked[j] in " \t\r\n\f\u000b":
            j += 1
        # 允许 final / alignas 等
        k = masked.find("{", j)
        semi = masked.find(";", j)
        if k < 0 or (semi >= 0 and semi < k):
            continue
        # 类名和类体之间出现括号，说明这是函数参数里的 class 关键字，
        # 或构造函数声明，不是类定义。
        if re.search(r"[()]", masked[m.end():k]):
            continue
        if _in_nested_scope(scope_positions, scope_counts, m.start()):
            continue
        depth = 0
        end = None
        for p in range(k, len(masked)):
            if masked[p] == "{":
                depth += 1
            elif masked[p] == "}":
                depth -= 1
                if depth == 0:
                    end = p
                    break
        if end is None:
            continue
        candidates.append((m.start(), k, end, kind))
    # 仅保留最外层类，嵌套类交给外层内容原样保留
    result = []
    for start, body_start, body_end, kind in candidates:
        nested = False
        for s2, _b2, e2, _k2 in result:
            if s2 < start and body_end < e2:
                nested = True
                break
        if nested:
            continue
        # 若已有类包含此候选，跳过；否则加入
        result.append((start, body_start, body_end, kind))
    # 去掉被其它更大范围包住的（按 body_start 排序后再次过滤）
    result.sort(key=lambda x: (x[1], -x[2]))
    filtered = []
    for item in result:
        start, body_start, body_end, kind = item
        if any(fs <= start and body_end <= fe for fs, _fb, fe, _fk in filtered):
            continue
        filtered.append(item)
    return filtered

# ---------------------------------------------------------------------------
# 类体分区
# ---------------------------------------------------------------------------

ACCESS_RE = re.compile(
    r'^\s*(?:(public|protected|private)\s+)?'
    r'(slots|Q_SLOTS|signals|Q_SIGNALS)\s*:'
    r'\s*(?://.*)?$'
)
PLAIN_ACCESS_RE = re.compile(
    r'^\s*(public|protected|private)\s*:\s*(?://.*)?$'
)
SIGNALS_RE = re.compile(r'^\s*(signals|Q_SIGNALS)\s*:\s*(?://.*)?$')

def section_category(line):
    """判断访问区标签属于哪一类。

    Args:
        line (str): 单行文本。

    Returns:
        str | None: ``public``/``protected``/``private``/``signals`` 等；
        不是访问区标签时返回 None。
    """
    m = ACCESS_RE.match(line)
    if m:
        access = m.group(1) or "public"
        kind = m.group(2)
        if kind in ("signals", "Q_SIGNALS"):
            return "signals"
        if kind in ("slots", "Q_SLOTS"):
            return access + "_slots"
        return access
    m = PLAIN_ACCESS_RE.match(line)
    if m:
        return m.group(1)
    if SIGNALS_RE.match(line):
        return "signals"
    return None

def split_sections(body, default_access):
    """返回 ``[(category, lines, states)]``，states 与 lines 逐行对应。

    ``category`` 为 public/public_slots/...；``states`` 是
    :func:`cxx_tools.standardize.header_steps._text.line_states` 的切片，
    记录每行行首是否位于跨行字面量/块注释中。

    访问标签只在**代码区**识别：注释、行注释与原始/普通字符串字面量里
    恰好以 ``public:``/``private:`` 开头的行不是访问标签。用
    ``strip_cpp_literals`` 掩码后的同一行做判定（注释/字面量被替换成
    空白，行号与宽度不变），再叠加行首状态位兜底。否则注释里的一行
    ``private:`` 会把 section 切开，重排后 ``/*`` 跨过其它代码、成员被
    搬进注释或字符串（二轮 H2S-01：``--apply`` 退出 0 但静默删代码）。
    """
    sections = []
    cur_cat = default_access
    cur_lines = []
    cur_states = []
    masked = strip_cpp_literals(body)
    lines = body.split("\n")
    # body 是 LF 文本（apply_preserving_newlines 已归一化），用 split("\n")
    # 与 line_states 的行边界保持一致：splitlines() 还会在 \f 等字符处断行，
    # 而重组时是按 "\n" 连接，两处口径必须相同。
    body_states = line_states(body)
    mlines = masked.split("\n")
    depth = 0
    for i, line in enumerate(lines):
        state = body_states[i] if i < len(body_states) else (False, False, False)
        # 行首仍在上一条跨行字面量/块注释里的行一律不是访问标签。
        in_literal_or_comment = state[0] or state[1]
        if depth == 0 and not in_literal_or_comment:
            # 掩码行里注释/字符串已变成空白；标签后的行尾注释不会影响
            # 三组正则（它们都允许尾随空白）。
            cat = section_category(mlines[i] if i < len(mlines) else "")
            if cat is not None:
                if cur_lines:
                    sections.append((cur_cat, cur_lines, cur_states))
                cur_cat = cat
                cur_lines = []
                cur_states = []
                # 保留访问标签后的行尾注释（不重复访问标签）
                mm = re.search(r'//(.*)$', line)
                if mm and mm.group(1).strip():
                    ind = re.match(r'^(\s*)', line).group(1)
                    cur_lines.append(ind + "  // " + mm.group(1).strip())
                    cur_states.append((False, False, False))
                continue
        cur_lines.append(line)
        cur_states.append(state)
        depth += brace_delta(mlines[i] if i < len(mlines) else "")
        if depth < 0:
            depth = 0
    if cur_lines:
        sections.append((cur_cat, cur_lines, cur_states))
    return sections

# ---------------------------------------------------------------------------
# 声明单元切分
# ---------------------------------------------------------------------------

_QT_MACRO_PREFIX_RE = re.compile(r'^(Q_[A-Za-z_0-9]+)(.*)$', re.S)

def is_standalone_macro(code):
    """判断一段代码是否是"独立宏单元"，而不是"宏前缀 + 声明"。

    判定按结构而不是按宏名：以 ``Q_`` 开头的文本，只有在宏名之后**没有声明
    内容**时才算独立宏，即宏名后为空（``Q_OBJECT``）、紧跟括号参数
    （``Q_PROPERTY(...)`` / ``Q_ENUM(...)``）、紧跟 ``=`` 或访问标签
    （``Q_SIGNALS:``）。

    像 ``Q_INVOKABLE void foo();``、``Q_DECL_EXPORT void bar();`` 这类"说明符
    宏 + 声明"一律按声明处理。否则一条声明会被劈成两半：``Q_INVOKABLE void``
    成为单独单元，函数名那半丢掉返回类型，直接产生语法错误。这个规则不依赖
    任何宏名清单，Qt 新增的说明符宏同样适用。

    Args:
        code (str): 声明单元（可含多行）或单行代码文本。

    Returns:
        bool: 是独立宏单元返回 True。
    """
    stripped = strip_line_comment(code).strip()
    match = _QT_MACRO_PREFIX_RE.match(stripped)
    if not match:
        return False
    rest = match.group(2).strip()
    return rest == "" or rest[0] in "(=:"

def _balances(line, state):
    """更新括号状态，并报告本行是否出现顶层函数体。

    Args:
        line (str): 源码行。
        state (tuple[int, int, int]): 行首的 (圆括号, 方括号, 花括号) 计数。

    Returns:
        tuple[tuple[int, int, int], bool, bool]: 行末状态、是否有顶层分号、
        本行是否出现顶层左花括号。第三项用来识别"单行内联函数体"
        （如 ``int f() const { return 1; }``）：它的花括号在同一行内配平，
        只看行末计数会漏判，导致把后面的成员吞进同一个单元。
    """
    s = strip_cpp_literals(line)
    paren, bracket, brace = state
    top_semi = False
    body = False
    for ch in s:
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == "{":
            brace += 1
            if paren == 0 and bracket == 0:
                body = True
        elif ch == "}":
            brace = max(0, brace - 1)
        elif ch == ";" and paren == 0 and bracket == 0 and brace == 0:
            top_semi = True
    return (paren, bracket, brace), top_semi, body

def split_units(lines, states=None):
    """把 section 内容拆成 ``(lines, kind)`` 列表。

    ``states`` 来自 :func:`_text.line_states`，逐行给出"行首是否在未闭合的
    字面量/块注释中、行末是否仍在块注释中"。声明单元必须整块包含附在末尾
    的跨行块注释：否则 ``int x; /* note`` 归入数据桶、注释续行 ``more */``
    会被当成下一条声明的一部分移到别的桶，重排后 ``*/`` 跑到 ``/*`` 前面，
    写出不可编译的头文件。

    Args:
        lines (list[str]): section 内的行（不含访问标签）。
        states (list[tuple[bool, bool, bool]] | None): 每行的状态；None 时
            视为全部为代码行（供不关心注释边界的调用方使用）。

    Returns:
        list[tuple[list[str], str]]: ``(单元行, kind)``。
    """
    units = []
    i = 0
    n = len(lines)
    if states is None:
        states = [(False, False, False)] * n

    def in_block_start(index):
        """返回 index 行行首是否位于未闭合块注释内。"""
        return states[index][1]

    def ends_in_block(index):
        """返回 index 行行末是否仍在未闭合块注释内。"""
        return states[index][2]

    def extend_comment(index):
        """返回跨行块注释结束后的下标（index 指向注释续行）。"""
        while index < n and in_block_start(index):
            index += 1
        return index

    while i < n:
        # 跳过 section 内空行；块注释内部的空行属于注释内容，不能当分隔。
        while i < n and not lines[i].strip() and not in_block_start(i):
            i += 1
        if i >= n:
            break
        start = i
        # 连续注释行归入本单元；块注释续行（行首标记可能是任意文字）一律
        # 算注释，并整块吞到注释关闭，避免把续行误当成下一条声明。
        while i < n:
            if in_block_start(i):
                i += 1
                continue
            if not is_comment_start(lines[i]):
                break
            i += 1
            if ends_in_block(i - 1):
                i = extend_comment(i)
        # 注释后如果直接结束，保留为 comment
        if i >= n:
            units.append((lines[start:i], "comment"))
            break
        # 跳过注释和声明之间的空行
        while i < n and not lines[i].strip() and not in_block_start(i):
            i += 1
        decl_start = i
        if decl_start >= n:
            units.append((lines[start:], "comment"))
            break

        # 宏 / 预处理行
        stripped = lines[decl_start].strip()
        if stripped.startswith("#"):
            j = extend_comment(decl_start + 1)
            units.append((lines[start:j], "other"))
            i = j
            continue
        if is_standalone_macro(stripped):
            # 宏可能跨行，按括号平衡收集
            state = (0, 0, 0)
            j = decl_start
            while j < n:
                state, _, _ = _balances(lines[j], state)
                j += 1
                if state[0] == 0 and state[1] == 0 and state[2] == 0:
                    break
            j = extend_comment(j)
            units.append((lines[start:j], "macro"))
            i = j
            continue

        # 普通声明/函数体
        state = (0, 0, 0)
        seen_brace = False
        j = decl_start
        while j < n:
            line = lines[j]
            state, top_semi, body = _balances(line, state)
            if state[2] > 0 or body:
                seen_brace = True
            j += 1
            if top_semi:
                break
            if seen_brace and state[2] == 0 and state[0] == 0 and state[1] == 0:
                # 函数体结束；若下一行是单独的 ;，一并包含
                if j < n and lines[j].strip() == ";":
                    j += 1
                break
        # 声明行尾开始的跨行块注释属于本声明单元，整块吞掉。
        j = extend_comment(j)
        units.append((lines[start:j], "decl"))
        i = j
    return units

# ---------------------------------------------------------------------------
# 单元分类
# ---------------------------------------------------------------------------

def unit_code(unit_lines):
    """提取声明单元中的有效代码行。

    Args:
        unit_lines (list[str]): 声明单元包含的行。

    Returns:
        str: 去掉注释后的代码文本。
    """
    code = []
    in_block = False
    for line in unit_lines:
        s = line
        if in_block:
            if "*/" in s:
                s = s.split("*/", 1)[1]
                in_block = False
            else:
                continue
        s = strip_line_comment(s)
        if "/*" in s:
            pre, rest = s.split("/*", 1)
            s = pre
            if "*/" not in rest:
                in_block = True
        code.append(s)
    return "\n".join(code).strip()

TYPE_RE = re.compile(
    r"^(using|typedef|friend|static_assert|enum|class|struct|union|template)\b")

def has_function_pointer(code):
    """判断代码中是否包含函数指针声明。

    Args:
        code (str): 声明代码。

    Returns:
        bool: 匹配函数指针形态时返回 True。
    """
    return re.search(r"\(\s*[*&]\s*[A-Za-z_]\w*\s*\)", code) is not None

def classify_unit(unit_lines):
    """把声明单元分类为宏、函数、数据或普通代码。

    Args:
        unit_lines (list[str]): 声明单元包含的行。

    Returns:
        str: ``macro``/``function``/``data``/``comment``/``other``。
    """
    code = unit_code(unit_lines)
    if not code:
        return "comment"
    s = code.strip()
    if is_standalone_macro(s):
        return "macro"
    if s.startswith("#"):
        return "other"
    if TYPE_RE.match(s):
        return "other"
    # 函数指针成员变量不是函数
    if has_function_pointer(s):
        return "data"
    # std::function<...> 成员变量里的括号不是函数参数
    if re.search(r'\bstd::function\s*<.*?>\s+[A-Za-z_]\w*\s*;', s):
        return "data"
    # 带 = 且有调用表达式的变量（QString m_s = QString();）归类为数据
    eq = s.find("=")
    first_paren = s.find("(")
    semi = s.rfind(";")
    if semi >= 0 and eq >= 0 and first_paren > eq:
        return "data"
    if first_paren >= 0:
        return "function"
    return "data"

# ---------------------------------------------------------------------------
# 重新组装
# ---------------------------------------------------------------------------

def add_section(out, label, units):
    """把一组单元追加到输出，并在需要时插入空行。

    Args:
        out (list[str]): 输出行列表。
        label (str): 访问区标签。
        units (list[list[str]]): 单元列表。
    """
    if not units:
        return
    if out and out[-1].strip():
        out.append("")
    out.append(label)
    for unit in units:
        out.extend(unit)

def _unit_bucket(category, kind):
    """返回声明单元应归入的输出桶名。

    访问区（category）与单元类型（kind）的组合决定成员去哪个桶；返回 None
    表示该单元不进入输出。

    独立注释（kind == "comment"）与声明单元走同一套访问区映射：注释留在
    它所在的访问区里，而不是被投到更早的 ``public``/``signals`` 桶。否则
    ``public slots:`` 末尾的说明注释会被搬到 ``public:`` 段，注释与它描述
    的槽位分离（二轮 H2S-01 的"注释桶 ≠ 声明桶"碎片问题的收尾）。

    Args:
        category (str): 访问区类别，见 :func:`section_category`。
        kind (str): :func:`classify_unit` 的单元类型。

    Returns:
        str | None: ``buckets`` 的键；不输出时返回 None。
    """
    if kind == "macro":
        return "macros"
    if kind == "data":
        if category.startswith("public"):
            return "public_data"
        if category.startswith("protected"):
            return "protected_data"
        if category == "signals":
            return "signals"
        return "private_data"
    # function / comment / other：signals 与 *_slots 的桶名与访问区同名。
    if category in ("signals", "public_slots", "protected_slots",
                    "private_slots"):
        return category
    if category.startswith("public"):
        return "public"
    if category.startswith("protected"):
        return "protected"
    return "private"


_TOKEN_RE = re.compile(r"[A-Za-z_]\w*|\d[\w.]*")


def _code_token_counter(text):
    """返回代码区 token 计数（屏蔽注释/字面量，去掉访问标签行）。

    重排只允许改变成员顺序与访问标签的写法，不允许增删/改写任何声明：
    屏蔽注释和字面量后，代码 token 的多重集合必须与原文一致。声明被搬进
    注释/字符串、注释里的假标签吞掉真标签，都会让计数发生变化。

    Args:
        text (str): 类体文本。

    Returns:
        collections.Counter[str]: token 计数。
    """
    masked = strip_cpp_literals(text)
    code_lines = [line for line in masked.split("\n")
                  if section_category(line) is None]
    return Counter(_TOKEN_RE.findall("\n".join(code_lines)))


def _block_comment_counter(text):
    """返回块注释内容的多重集合。

    声明单元整块移动时注释内容不变；``/*`` 与 ``*/`` 的配对位置被重排
    改变（把代码搬进注释、或把一条注释切成两段）时内容区间会变。只看
    开启/关闭次数是发现不了这种错位的。

    Args:
        text (str): 类体文本。

    Returns:
        collections.Counter[str]: 注释内容计数。
    """
    return Counter(item[0] for item in block_comment_texts(text))


def _reordered_body_is_safe(original, updated):
    """写回前自检：重排不得改变注释内容与代码 token 集合，且括号局部配平。

    ``split_units`` 是按行启发式切分声明单元的；一旦遇到未覆盖的注释/字符串
    形态而切错边界，把结果写回就会破坏源码语法（S1：尾随跨行块注释被拆散，
    ``--apply`` 退出 0 但写出不可编译的头文件；二轮 H2S-01：注释/原始字符串
    里的假访问标签把 section 切开，代码被搬进注释）。这里在替换类体前做四项
    与排序无关的不变量检查，任一不满足就跳过该类：

    1. 块注释的开启/关闭次数、以及结尾是否仍处于块注释内必须与原文一致；
    2. 每个块注释的**内容**多重集合必须一致——注释配对错位时计数不变但
       内容区间会变，只有比较内容才能发现"代码被搬进注释"；
    3. 代码区（屏蔽注释/字面量后）token 的多重集合必须一致——成员集合、
       访问标签之外的声明内容不得增删；
    4. 代码区花括号/圆括号/方括号在原文与结果中都必须局部配平。

    访问标签行不参与 token 比较：重排本来就会按约定规范它们的写法
    （``public slots:`` 写成 ``public Q_SLOTS:`` 等）。

    Args:
        original (str): 原类体文本（不含外层花括号）。
        updated (str): 重排后的类体文本。

    Returns:
        bool: 结果可以安全写回时返回 True。
    """
    original_stats = block_comment_stats(original)
    if original_stats != block_comment_stats(updated):
        return False
    # 原文本身就在块注释里结束（被截断的头文件）：无法确认安全，保持原样。
    if original_stats[2]:
        return False
    if _block_comment_counter(original) != _block_comment_counter(updated):
        return False
    if _code_token_counter(original) != _code_token_counter(updated):
        return False
    masked_original = strip_cpp_literals(original)
    masked_updated = strip_cpp_literals(updated)
    for opening, closing in (("{", "}"), ("(", ")"), ("[", "]")):
        if (masked_original.count(opening)
                != masked_original.count(closing)):
            return False
        if masked_updated.count(opening) != masked_updated.count(closing):
            return False
    return True


def process_class_body(body, is_struct):
    """按访问区和成员类型重排类体。

    Args:
        body (str): 类体文本，不含外层花括号。
        is_struct (bool): 是否为 struct。

    Returns:
        list[str] | None: 重排后的行列表；自检不通过时返回 None（调用方
        保持原类体并计入 skipped）。
    """
    default = "public" if is_struct else "private"
    sections = split_sections(body, default)

    buckets = {
        "public": [], "public_slots": [],
        "signals": [],
        "protected": [], "protected_slots": [],
        "private": [], "private_slots": [],
        "public_data": [], "protected_data": [], "private_data": [],
        "macros": [],
    }
    for cat, content, states in sections:
        for unit, kind in split_units(content, states):
            bucket = _unit_bucket(cat, classify_unit(unit))
            if bucket is not None:
                buckets[bucket].append(unit)

    out = []
    if buckets["macros"]:
        for m in buckets["macros"]:
            out.extend(m)
    add_section(out, "public:", buckets["public"])
    add_section(out, "public Q_SLOTS:", buckets["public_slots"])
    add_section(out, "Q_SIGNALS:", buckets["signals"])
    add_section(out, "public:", buckets["public_data"])
    add_section(out, "protected:", buckets["protected"])
    add_section(out, "protected Q_SLOTS:", buckets["protected_slots"])
    add_section(out, "protected:", buckets["protected_data"])
    add_section(out, "private:", buckets["private"])
    add_section(out, "private Q_SLOTS:", buckets["private_slots"])
    add_section(out, "private:", buckets["private_data"])
    if not _reordered_body_is_safe(body, "\n".join(out)):
        return None
    return out

def _line_index(offsets, position):
    """返回偏移量所在的行号（按行首偏移二分）。

    Args:
        offsets (list[int]): :func:`line_offsets` 返回的行首偏移。
        position (int): 字符偏移。

    Returns:
        int: 行号索引。
    """
    return bisect_left(offsets, position + 1) - 1


def process_text(text):
    """重排文本中所有最外层类的成员区。

    先在原文本上把所有类的替换算出来（类区间互不重叠，偏移都相对原
    文本），最后从后往前一次性拼接。旧实现每处理一个类都 ``splitlines``
    并重建全文行索引，单文件类数 × 行数呈二次复杂度（二轮 H2S-03：
    1 MB/1000 类 17.8 s）；现在全文只切分一次，最终只拼接一次，复杂度
    与文件大小线性相关。

    Args:
        text (str): 头文件文本。

    Returns:
        tuple[str, int, int]: ``(处理后文本, 处理类数, 跳过类数)``。
    """
    classes = find_classes(text)
    if not classes:
        return text, 0, 0
    lines = text.splitlines(True)
    offsets = line_offsets(text)
    processed = 0
    skipped = 0
    replacements = []
    for _start, body_start, body_end, kind in classes:
        l0 = _line_index(offsets, body_start)
        l1 = _line_index(offsets, body_end)
        if l0 < 0 or l1 < 0 or l0 >= len(lines) or l1 >= len(lines):
            continue
        # 类体内容：body_start+1 到 body_end；保留花括号行
        open_line = lines[l0]
        open_pos = body_start - offsets[l0]
        close_line = lines[l1]
        close_pos = body_end - offsets[l1]
        # 花括号行上还有其它代码时不处理，避免丢失行内内容
        if open_line[open_pos + 1:].strip() or close_line[:close_pos].strip():
            continue
        # 提取类体文本
        body_text = text[body_start + 1:body_end]
        # 条件编译类不重排：否则可能把 access label/信号移入或移出 #ifdef，
        # 导致 moc 与编译器看到的成员集合不一致。
        if has_conditional_directive(body_text):
            skipped += 1
            continue
        new_body_lines = process_class_body(body_text, kind == "struct")
        if new_body_lines is None:
            # 写回前自检不通过（注释内容/代码 token 集合/括号配平不可信）：
            # 保持原类体。
            skipped += 1
            continue
        # 维持原类体缩进风格：直接使用行内容（已有缩进）
        prefix = open_line[:open_pos + 1]
        suffix = close_line[close_pos:]
        new_lines = []
        if prefix:
            new_lines.append(prefix + ("\n" if open_line.endswith("\n") else ""))
        else:
            new_lines.append("{" + ("\n" if open_line.endswith("\n") else ""))
        for line in new_body_lines:
            new_lines.append(line + "\n")
        if suffix.strip():
            new_lines.append(suffix)
        else:
            new_lines.append("};\n" if close_line.endswith("\n") else "};")
        replacement = "".join(new_lines)
        # 计算替换区间：从类体左花括号行开始到闭合行结束
        begin = offsets[l0]
        end = offsets[l1] + len(lines[l1])
        replacements.append((begin, end, replacement))
        processed += 1
    # 类区间互不重叠且都在原文本偏移上：从后往前拼接即可，无需重建索引。
    for begin, end, replacement in reversed(replacements):
        text = text[:begin] + replacement + text[end:]
    return text, processed, skipped


def transform_with_stats(text):
    """重排类成员区，并返回处理/跳过统计。

    Args:
        text (str): 头文件文本。

    Returns:
        tuple[str, dict]: 重排后的文本和 ``{"classes": int, "skipped": int}``。
    """
    stats = {"classes": 0, "skipped": 0}

    def run(value):
        """执行一次类区重排并记录统计。"""
        result, processed, skipped = process_text(value)
        stats["classes"] = processed
        stats["skipped"] = skipped
        return result

    return apply_preserving_newlines(text, run), stats
