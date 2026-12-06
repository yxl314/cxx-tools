# -*- coding: utf-8 -*-
"""按项目约定对齐 C++ 头文件注释。

这是 cxx-standardize 流水线中的头文件内部步骤（由
``[standardize].header_steps = true`` 显式开启，不是可配置插件），
只做纯文本变换：输入头文件文本，输出注释对齐后的文本；文件发现、check/apply
和暂存由 standardize 流水线负责。

规则:
1. 成员变量行尾注释:
   - 只处理类/结构体作用域内的成员变量；
   - 整个头文件统一一列；
   - 以最长成员声明为基准，按 tab_width 留出固定列宽；
   - use_tabs=False 时用空格填充，True 时用 Tab 填充；
   - 预处理指令（#define 等）的行尾注释只归一化为一个空格，不参与列对齐。
2. Doxygen 注释:
   - 支持 /// 行注释和 /** ... */ 块注释；
   - 支持 \\ 和 @ 两种命令形式；
   - 支持 brief/param/return/note/warning/file 等常用命令；
   - 整个头文件统一一列，续行与首行说明文字对齐；
   - \\code / \\verbatim 代码块内容保持原样。
3. 只对齐，不改变代码或注释文字；只处理 .h / .hpp。
"""


import re

from cxx_tools.common.cpp import strip_cpp_literals

from ._doxygen import (CODE_END_RE, CODE_START_RE, _clean_description,
                       _next_code_line, collect_block_doxygen,
                       parse_doxygen_line)
from ._text import (apply_preserving_newlines, in_template_parameter_list,
                    line_states, split_line_comment)

DEFAULT_TAB_WIDTH = 4
MIN_TABS = 3


def visual_width(text, tab_width):
    """计算文本在指定 Tab 宽度下的显示列数。

    Args:
        text (str): 文本。
        tab_width (int): Tab 宽度。

    Returns:
        int: 显示列数。
    """
    col = 0
    for ch in text:
        if ch == "\t":
            col = (col // tab_width + 1) * tab_width
        else:
            col += 1
    return col


def advance_tabs(col, count, tab_width):
    """从当前列继续前进指定数量的 Tab。

    Args:
        col (int): 当前显示列。
        count (int): Tab 数量。
        tab_width (int): Tab 宽度。

    Returns:
        int: 前进后的显示列。
    """
    for _ in range(count):
        col = (col // tab_width + 1) * tab_width
    return col


def pad_tabs(text, target, tab_width):
    """用 Tab 把文本填充到目标列。

    Args:
        text (str): 文本。
        target (int): 目标显示列。
        tab_width (int): Tab 宽度。

    Returns:
        str: 填充后的文本。
    """
    while visual_width(text, tab_width) < target:
        text += "\t"
    return text


def pad_to(text, target, tab_width, use_tabs):
    """把文本填充到目标显示列。

    Args:
        text (str): 文本。
        target (int): 目标显示列。
        tab_width (int): Tab 宽度。
        use_tabs (bool): 是否用 Tab 填充；否则用空格。

    Returns:
        str: 填充后的文本。
    """
    if use_tabs:
        return pad_tabs(text, target, tab_width)
    while visual_width(text, tab_width) < target:
        text += " "
    return text


def fit_target(records, target, tab_width, column_limit):
    """把对齐目标收进列宽预算，必要时返回 None 表示放弃对齐。

    clang-format 会按自己的列宽上限重新折行：一旦本步骤把某行撑过上限，
    下一轮格式化就会改动代码，进而改变最长代码宽度、使对齐列漂移，形成
    两次运行结果不一致。这里保证本步骤输出的行不超过上限，从根上消除该回路。

    行宽按 UTF-8 字节计数（clang-format 的 ColumnLimit 对中日韩字符同样按
    字节计），因此注释里含中文时也能与 formatter 的判断保持一致。

    Args:
        records (list[tuple[str, str, str]]): ``(代码, 注释标记, 注释文本)``。
        target (int): 期望的对齐列（显示列）。
        tab_width (int): Tab 显示宽度。
        column_limit (int): 列宽上限（字节）；0 表示不限制。

    Returns:
        int | None: 满足预算的最大目标列；无解时返回 None。
    """
    if column_limit <= 0 or not records:
        return target
    min_target = max(visual_width(code, tab_width) for code, _, _ in records) + 1
    candidate = target
    while candidate >= min_target:
        fits = True
        for code, marker, ctext in records:
            pad = max(0, candidate - visual_width(code, tab_width))
            width = (len(code.encode("utf-8")) + pad
                     + len(marker.encode("utf-8")) + 1
                     + len(ctext.encode("utf-8")))
            if width > column_limit:
                fits = False
                break
        if fits:
            return candidate
        candidate -= 1
    return None


def is_member_variable_decl(code):
    """判断类作用域中的一行是否是成员变量声明（不含函数、宏、枚举等）。"""
    s = code.strip()
    if not s.endswith(";"):
        return False
    if s.startswith("#"):
        return False
    if re.search(
            r"\b(using|typedef|friend|static_assert|Q_OBJECT|Q_PROPERTY|"
            r"enum|class|struct|namespace|template)\b", s):
        return False
    # 函数指针成员变量，例如 void (*m_cb)(int);
    if re.search(r'\(\s*(?:[A-Za-z_]\w*::)?\s*[*&]\s*[A-Za-z_]\w*\s*\)', s):
        return True
    # 带初始化器的成员变量：只看等号左边的声明部分，避免把初始化的函数调用误判为函数
    left = s.split("=", 1)[0].strip()
    # std::function 等模板类型中的括号不算函数参数；但 std::function 作为返回类型时仍是函数
    if "std::function" in left:
        if re.search(r'\bstd::function\s*<.*?>\s+[A-Za-z_]\w*\s*\(', s):
            return False
        return True
    if "(" in left or ")" in left or "{" in left or "}" in left:
        return False
    # 必须能找到一个成员变量名（允许数组、位域、初始化器）
    left = left.rstrip(";").rstrip()
    return re.search(
        r"[A-Za-z_]\w*\s*(?:\[[^\]]*\]\s*)?(?::\s*\d+)?\s*$",
        left) is not None


class ClassScopeTracker:
    """跟踪 class/struct 作用域和花括号深度。"""

    def __init__(self):
        """初始化花括号深度和类作用域栈。"""
        self.depth = 0
        self.class_depths = []
        self.pending_class = False

    def _code_for_braces(self, line):
        """提取只用于花括号判断的代码。

        Args:
            line (str): 单行文本。

        Returns:
            str: 去掉行注释和字符串字面量后的文本。
        """
        # 去掉行注释（块注释通常已在文件级处理过）
        code = split_line_comment(line)
        if code:
            line = code[0]
        # 去掉字符串/字符常量，避免其中 { } 干扰
        line = re.sub(r'"(?:\\.|[^"\\])*"', "\"\"", line)
        line = re.sub(r"'(?:\\.|[^'\\])*'", "''", line)
        return line

    def at_class_scope(self):
        """判断当前花括号深度是否正好位于类作用域。

        Returns:
            bool: 位于类作用域时返回 True。
        """
        return bool(self.class_depths) and self.depth == self.class_depths[-1]

    def feed(self, line):
        """更新花括号深度和类作用域状态。

        Args:
            line (str): 单行文本。
        """
        code = self._code_for_braces(line)
        # 识别 class/struct 定义；模板参数里的 class T 不能当作类定义。
        class_matches = list(re.finditer(
            r'\b(?:class|struct)\s+([A-Za-z_]\w*)', code))
        class_matches = [match for match in class_matches
                         if not in_template_parameter_list(code, match.start())]
        if class_matches and not re.search(r'\benum\s+(?:class|struct)\b', code):
            if not re.search(r'\bfriend\s+(?:class|struct)\b', code):
                self.pending_class = True
        if self.pending_class and ";" in code and "{" not in code:
            self.pending_class = False

        for ch in code:
            if ch == "{":
                self.depth += 1
                if self.pending_class:
                    self.class_depths.append(self.depth)
                    self.pending_class = False
            elif ch == "}":
                if self.class_depths and self.depth == self.class_depths[-1]:
                    self.class_depths.pop()
                if self.depth > 0:
                    self.depth -= 1


def process_text(text, tab_width, use_tabs=False, column_limit=0,
                 align_members=True):
    """对齐文本中的成员变量注释和 Doxygen 注释。

    Args:
        text (str): 头文件文本。
        tab_width (int): Tab 显示宽度。
        use_tabs (bool): 是否用 Tab 填充；False 时用空格。
        column_limit (int): 列宽上限（字节，0 表示不限制）。对齐结果超出
            上限时自动收窄目标列；收窄到放不下就整组退回单空格，保证不产生
            会被 clang-format 再次折行的超长行。
        align_members (bool): 是否负责成员变量行尾注释的列对齐。clang-format
            开启 AlignTrailingComments 时由它负责（它每次都会重写全部行，
            两个对齐器必然互相覆盖），这里传 False 只保留 Doxygen 对齐。

    Returns:
        tuple[str, int, int]: ``(处理后文本, 成员注释数, Doxygen 数)``。
    """
    # 处理块注释，避免其中的 //、{ } 干扰；保留行结构
    # 行尾换行原样保留（包括文件末尾多余空行），避免每次运行都变化
    trailing_newlines = re.search(r'\n*$', text).group(0)
    body = text[:-len(trailing_newlines)] if trailing_newlines else text
    cleaned = strip_cpp_literals(body)
    # body 是 LF 文本；用 split("\n") 与 line_states 的行边界保持一致，
    # 避免 splitlines() 把 \f 等字符也当换行导致行号错位。
    lines = body.split("\n")
    clean_lines = cleaned.split("\n")
    literal_states = line_states(body)
    if len(clean_lines) < len(lines):
        clean_lines.extend([""] * (len(lines) - len(clean_lines)))
    while len(literal_states) < len(lines):
        literal_states.append((False, False, False))

    tracker = ClassScopeTracker()
    member_records = []   # (line_index, code, marker, text)
    preprocessor_records = []  # (line_index, code, marker, text)
    dox_records = []      # (line_index, prefix, desc)
    cont_records = []     # (line_index, indent, text, 是否来自块注释)
    last_was_tag = False

    next_code_lines = [
        _next_code_line(lines, index) for index in range(len(lines))]
    (block_records, block_continuations,
     block_single_records, block_skip) = collect_block_doxygen(
        lines, next_code_lines,
        [state[0] for state in literal_states])
    dox_records.extend(block_records)
    cont_records.extend(block_continuations)

    in_code_block = False
    for i, line in enumerate(lines):
        if i in block_skip:
            tracker.feed(clean_lines[i])
            continue
        if literal_states[i][0] or literal_states[i][1]:
            # 行首位于跨行字面量（原始/普通字符串）或未被收集的块注释内：
            # 这一行是字面量/注释内容，即使以 /// 开头也不是 Doxygen 行注释，
            # 整行保持原样（改写会改变字符串常量或注释结构）。
            tracker.feed(clean_lines[i])
            continue
        if CODE_START_RE.match(line):
            in_code_block = True
            last_was_tag = False
            tracker.feed(clean_lines[i])
            continue
        if CODE_END_RE.match(line):
            in_code_block = False
            last_was_tag = False
            tracker.feed(clean_lines[i])
            continue
        if in_code_block:
            tracker.feed(clean_lines[i])
            continue

        # Doxygen 注释行
        d = parse_doxygen_line(line, next_code_lines[i])
        if d is not None:
            prefix, desc = d
            if desc:
                dox_records.append((i, prefix, desc))
            last_was_tag = bool(desc)
        else:
            m = re.match(r'^(\s*)///(?![<!])\s*(.*)$', line.rstrip("\r\n"))
            if m is not None:
                cont_text = _clean_description(m.group(2))
                if not cont_text:
                    last_was_tag = False
                elif last_was_tag and len(cont_text) > 1:
                    cont_records.append((i, m.group(1), cont_text, False))
            else:
                last_was_tag = False
                sc = split_line_comment(line)
                if sc is not None:
                    code, marker, ctext = sc
                    # 预处理指令的行尾注释单独归一化，不参与成员列对齐。
                    if line.lstrip().startswith("#"):
                        if ctext:
                            preprocessor_records.append(
                                (i, code.rstrip(), marker, ctext))
                    # 成员变量行尾注释：只处理 class/struct 作用域
                    elif (tracker.at_class_scope() and ctext
                          and is_member_variable_decl(code)):
                        member_records.append((i, code.rstrip(), marker, ctext))
        tracker.feed(clean_lines[i])

    # 计算并重新生成 Doxygen 行
    out = list(lines)
    if dox_records or block_single_records:
        prefixes = [visual_width(p, tab_width) for _, p, _ in dox_records]
        prefixes.extend(
            visual_width(p, tab_width) for _, p, _, _ in block_single_records)
        max_prefix = max(prefixes)
        target = advance_tabs(max_prefix, MIN_TABS, tab_width)
        fitted = fit_target(
            [(p, "", d) for _, p, d in dox_records], target, tab_width,
            column_limit)
        target = fitted if fitted is not None else None
        for i, prefix, desc in dox_records:
            # 预算内无法对齐时退回一个空格：行不超列宽，产出仍然稳定。
            out[i] = (prefix + " " + desc if target is None
                      else pad_to(prefix, target, tab_width, use_tabs) + desc)
        # \brief / \param / \return 的换行说明：续行文字与首行说明同列。
        # 行注释续行用 "///"，块注释续行必须保留 "*" 前缀（改写会改变注释
        # 结构/渲染）。
        for i, indent, text, from_block in cont_records:
            head = indent + (" *" if from_block else "///")
            out[i] = (head + " " + text if target is None
                      else pad_to(head, target, tab_width, use_tabs) + text)
        for i, prefix, desc, suffix in block_single_records:
            out[i] = (prefix + " " + desc + suffix if target is None
                      else pad_to(prefix, target, tab_width, use_tabs)
                      + desc + suffix)

    # 计算并重新生成成员变量行尾注释
    if member_records and align_members:
        max_code = max(visual_width(c, tab_width) for _, c, _, _ in member_records)
        target = advance_tabs(max_code, MIN_TABS, tab_width)
        fitted = fit_target(
            [(c, m, t) for _, c, m, t in member_records],
            target, tab_width, column_limit)
        for i, code, marker, ctext in member_records:
            if fitted is None:
                # 预算内无法对齐：统一退回一个空格，输出仍然稳定。
                out[i] = code + " " + marker + " " + ctext
            else:
                out[i] = pad_to(
                    code, fitted, tab_width, use_tabs) + marker + " " + ctext

    # 预处理指令的注释固定为一个空格，不做列对齐。
    for i, code, marker, ctext in preprocessor_records:
        out[i] = code + " " + marker + " " + ctext

    handled = len(member_records) if align_members else 0
    return "\n".join(out) + trailing_newlines, handled, len(dox_records)


def transform_with_stats(text, tab_width=DEFAULT_TAB_WIDTH, use_tabs=False,
                         column_limit=0, align_members=True):
    """对齐注释，并返回成员/Doxygen 注释数量。

    Args:
        text (str): 头文件文本。
        tab_width (int): Tab 显示宽度，必须大于 0。
        use_tabs (bool): 是否用 Tab 填充；False 时用空格。
        column_limit (int): 列宽上限（字节，0 表示不限制）。
        align_members (bool): 是否负责成员变量行尾注释的列对齐。

    Returns:
        tuple[str, dict]: 对齐后的文本和
        ``{"members": int, "doxygen": int}`` 统计。
    """
    stats = {"members": 0, "doxygen": 0}

    def run(value):
        """执行一次注释对齐并记录统计。"""
        result, members, doxygen = process_text(
            value, tab_width, use_tabs, column_limit, align_members)
        stats["members"] = members
        stats["doxygen"] = doxygen
        return result

    return apply_preserving_newlines(text, run), stats
