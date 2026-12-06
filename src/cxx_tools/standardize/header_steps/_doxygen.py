# -*- coding: utf-8 -*-
"""Doxygen 注释解析与多行/单行块注释收集。

这里只负责把 ``///``、``/** ... */`` 注释拆成可对齐的前缀和说明，
不负责成员注释或最终列宽策略。
"""

import re


DOX_COMMANDS = (
    "brief|param|return|retval|throws|exception|note|warning|attention|"
    "see|sa|file|author|date|since|deprecated|todo|bug|test|pre|post|"
    "invariant|remark|remarks")
DOX_RE = re.compile(
    r'^(\s*)///[ \t]*([@\\])(' + DOX_COMMANDS + r')\b[ \t]*(.*)$')
CODE_START_RE = re.compile(
    r'^\s*///[ \t]*[@\\](?:code|verbatim)\b')
CODE_END_RE = re.compile(
    r'^\s*///[ \t]*[@\\](?:endcode|endverbatim)\b')


def _clean_description(text):
    """把注释说明中的对齐空白归一化。

    Args:
        text (str): 注释说明文字。

    Returns:
        str: 去掉首尾空白、内部连续空格/Tab 合并为一个空格后的文字。
    """
    return re.sub(r"[ \t]+", " ", text).strip()


def _next_code_line(lines, index):
    """返回注释行之后的第一条代码行。

    Args:
        lines (list[str]): 文件所有行。
        index (int): 当前注释行的下标。

    Returns:
        str: 下一条代码行；没有代码时返回空串。
    """
    cursor = index + 1
    while cursor < len(lines):
        stripped = lines[cursor].strip()
        if not stripped or stripped.startswith("//"):
            cursor += 1
            continue
        return lines[cursor]
    return ""


def _brief_names_declaration(name, declaration):
    """判断 ``\\brief`` 后的第一个 token 是否是声明中的符号。

    Args:
        name (str): ``\\brief`` 后的第一个 token。
        declaration (str): 注释块后的第一条代码行。

    Returns:
        bool: token 出现在声明中时返回 True。
    """
    if not name or not declaration:
        return False
    if not re.match(r"^[A-Za-z_~]", name):
        return False
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])"
    return re.search(pattern, declaration) is not None


def parse_doxygen_line(line, declaration=""):
    """返回 (prefix, description) 或 None。prefix 按原注释格式重建。

    Args:
        line (str): 当前注释行。
        declaration (str): 注释块后的第一条代码行，用于判断 ``\\brief``
            后是否带函数/类型名。

    Returns:
        tuple[str, str] | None: ``(对齐前缀, 说明文字)``；不是
        ``\\brief``/``\\param``/``\\return`` 行时返回 None。
    """
    m = DOX_RE.match(line.rstrip("\r\n"))
    if not m:
        return None
    indent, marker, tag, raw = m.groups()
    rest = _clean_description(raw)
    base = indent + "/// " + marker
    if tag == "return":
        return base + tag, rest

    if tag == "param":
        pm = re.match(r'^(\[[^\]]+\]\s+)?(\S+)(?:\s+(.*))?$', rest)
        if not pm:
            return None
        direction = pm.group(1) or ""
        name = pm.group(2)
        desc = _clean_description(pm.group(3) or "")
        return base + "param " + direction + name, desc

    # 类注释常见写法: \brief The Xxx class 说明
    class_m = re.match(r'^(The|A|An)\s+([A-Za-z_]\w*)\s+class\b\s*(.*)$', rest)
    if tag == "brief" and class_m:
        prefix = (base + "brief " + class_m.group(1) + " "
                  + class_m.group(2) + " class")
        return prefix, _clean_description(class_m.group(3))

    if tag == "brief":
        # 第一个 token 只在确实是声明符号时作为名称；否则整段都是说明。
        parts = rest.split(None, 1)
        if not parts:
            return None
        name = parts[0]
        desc = parts[1] if len(parts) > 1 else ""
        if len(parts) > 1 and _brief_names_declaration(name, declaration):
            return base + "brief " + name, desc
        return base + "brief", rest

    # 其它命令：命令与说明之间用统一列对齐，不要求名称。
    return base + tag, rest


BLOCK_OPEN_RE = re.compile(r'^(\s*)/\*(?:\*|!)')


def collect_block_doxygen(lines, next_code_lines, literal_starts=None):
    """收集多行 ``/** ... */`` Doxygen 块中的待对齐行。

    Args:
        lines (list[str]): 文件所有行。
        next_code_lines (list[str]): 每行之后的第一条代码行。
        literal_starts (list[bool] | None): 每行行首是否位于跨行字面量内。
            原始字符串里以 ``/**`` 开头的行不是注释，必须跳过；None 表示
            调用方没有提供该信息。

    Returns:
        tuple[list, list, list, set]: 多行记录、续行记录、单行记录和跳过行号。
        续行记录为 ``(行号, 缩进, 说明文字, 是否来自块注释)``：块注释的续行
        必须用 ``*`` 前缀重建，不能改写成 ``///``。
    """
    records = []
    continuations = []
    single_records = []
    skipped = set()
    index = 0
    while index < len(lines):
        if literal_starts is not None and literal_starts[index]:
            index += 1
            continue
        opening = BLOCK_OPEN_RE.match(lines[index])
        if opening is None:
            index += 1
            continue
        start = index
        indent = opening.group(1)
        start_text = lines[start].split("/*", 1)[1].lstrip("*")
        if "*/" in start_text:
            content = start_text.split("*/", 1)[0].strip()
            parsed = parse_doxygen_line(
                "/// " + content, next_code_lines[start])
            if parsed is not None:
                prefix, desc = parsed
                if desc:
                    single_prefix = indent + "/**" + prefix[len("///"):]
                    single_records.append((start, single_prefix, desc, " */"))
            index += 1
            continue
        end = start + 1
        while end < len(lines) and "*/" not in lines[end]:
            end += 1
        if end >= len(lines):
            break
        close_text = lines[end].split("*/", 1)[0]
        if start_text.strip() or close_text.strip():
            index = end + 1
            continue
        declaration = next_code_lines[end]
        last_was_tag = False
        in_code = False
        collected = []
        for line_index in range(start + 1, end):
            match = re.match(r'^(\s*)\*(.*)$', lines[line_index])
            if match is None:
                continue
            body = match.group(2)
            if body.startswith(" "):
                body = body[1:]
            if CODE_START_RE.match("/// " + body):
                in_code = True
                last_was_tag = False
                continue
            if CODE_END_RE.match("/// " + body):
                in_code = False
                last_was_tag = False
                continue
            if in_code:
                continue
            if not body.strip():
                last_was_tag = False
                continue
            parsed = parse_doxygen_line("/// " + body, declaration)
            if parsed is None:
                if last_was_tag and len(body.strip()) > 1:
                    continuations.append(
                        (line_index, indent, _clean_description(body), True))
                else:
                    last_was_tag = False
                continue
            prefix, desc = parsed
            block_prefix = indent + " *" + prefix[len("///"):]
            if desc:
                collected.append((line_index, block_prefix, desc))
            last_was_tag = bool(desc)
        records.extend(collected)
        skipped.update(range(start, end + 1))
        index = end + 1
    return records, continuations, single_records, skipped


