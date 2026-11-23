# -*- coding: utf-8 -*-
"""轻量 TOML 子集解析器（零第三方依赖，随工具一起分发）。

工具要求 Python 3.8+，而标准库 ``tomllib`` 到 Python 3.11 才加入；为了让
3.8/3.9/3.10 也能只靠标准库运行，这里自行实现配置读取用到的 TOML 子集：
表（点分表/嵌套表，点号两侧允许空白、支持带引号的键）、点分键
（``a.b = 1``）、双引号与单引号字符串（含转义）、布尔、整数（十进制/
十六进制/八进制/二进制/下划线分隔）、浮点（含 inf/nan）、数组（可跨行）
和行内表。注释、行尾注释、CRLF 与 UTF-8 BOM 均可处理；所有解析错误都带
行号。

不支持完整 TOML 规范里的日期时间、多行字符串、数组表（``[[x]]``）等与
配置无关的语法；遇到不支持的写法会抛 :class:`TomlError` 而不是静默丢弃。
支持范围内的语法按 TOML 规范严格校验：重复键、重复表头、行内表后继续用
表头扩展、行内表尾逗号、行内表跨行、整数前导零等非法写法一律报错并带
行号，不提供宽松合并（与 tomllib 行为对齐）；支持范围之外同样只做明确
报错，不提供宽松写法。

维护约定：本文件是 cxx-tools 的单仓唯一实现，其他模块只允许从这里导入，
不得再复制副本。修改解析器时必须同步更新 ``tests/unit/common/test_toml.py``
里的哈希常量——护栏测试会拦住“改了实现但忘记同步”的改动。
"""

from __future__ import annotations

import re

# \u 后跟 4 位十六进制，\U 后跟 8 位。这两个数字是 TOML 规范的一部分，
# 写成就地字面量时读代码的人得回去查规范。
UNICODE_ESCAPE_WIDTH = 4
LONG_UNICODE_ESCAPE_WIDTH = 8


class TomlError(Exception):
    """TOML 文本无法解析时抛出的异常。"""

    def __init__(self, message, line=None):
        """初始化。

        Args:
            message (str): 错误描述，不含行号。
            line (int | None): 出错的行号；None 表示与具体行无关。
        """
        self.message = message
        self.line = line
        Exception.__init__(self, self._text())

    def _text(self):
        """返回带行号的错误描述。

        Returns:
            str: 错误描述。
        """
        if self.line is not None:
            return "line %d: %s" % (self.line, self.message)
        return self.message


_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DEC_INT_RE = re.compile(r"^[+-]?[0-9](?:_?[0-9])*$")
_HEX_INT_RE = re.compile(r"^[+-]?0[xX][0-9a-fA-F](?:_?[0-9a-fA-F])*$")
_OCT_INT_RE = re.compile(r"^[+-]?0[oO][0-7](?:_?[0-7])*$")
_BIN_INT_RE = re.compile(r"^[+-]?0[bB][01](?:_?[01])*$")
# TOML 浮点：小数必须有小数点两侧的数字，指数形式可无小数点；另有 inf/nan。
_FLOAT_RE = re.compile(
    r"^[+-]?(?:[0-9](?:_?[0-9])*\.[0-9](?:_?[0-9])*"
    r"(?:[eE][+-]?[0-9](?:_?[0-9])*)?"
    r"|[0-9](?:_?[0-9])*[eE][+-]?[0-9](?:_?[0-9])*"
    r"|inf|nan)$")


def _iter_unquoted(text):
    """逐字符产出 ``(下标, 字符)``，跳过字符串内部的字符。

    去注释、分键值、算括号深度三个扫描器都只关心"字符串之外"的字符。各自
    复制一遍引号状态机的话，将来支持多行字符串或新的转义时得同时改三处。

    Args:
        text (str): 待扫描的文本。

    Yields:
        tuple: ``(index, char)``；字符串内部的字符不会产出。
    """
    quote = None
    escaped = False
    for index, char in enumerate(text):
        if quote == '"':
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = None
            continue
        if quote == "'":
            if char == "'":
                quote = None
            continue
        if char == '"' or char == "'":
            quote = char
            continue
        yield index, char


def _strip_comment(line):
    """去掉字符串之外的行内注释。

    Args:
        line (str): 原始行。

    Returns:
        str: 去掉注释后的内容。
    """
    for index, char in _iter_unquoted(line):
        if char == "#":
            return line[:index]
    return line


def _split_key_value(text):
    """在第一个字符串之外的等号处分割键和值。

    Args:
        text (str): 形如 ``key = value`` 的文本。

    Returns:
        tuple: ``(键, 值)``，两端空白已去掉。

    Raises:
        TomlError: 没有等号。
    """
    for index, char in _iter_unquoted(text):
        if char == "=":
            return text[:index].strip(), text[index + 1:].strip()
    raise TomlError("expected '=' in assignment")


def _find_unquoted(text, char, start=0):
    """返回字符串之外第一个指定字符的下标。

    Args:
        text (str): 待扫描文本。
        char (str): 要查找的字符。
        start (int): 起始下标。

    Returns:
        int: 下标；找不到返回 -1。
    """
    for index, current in _iter_unquoted(text):
        if index >= start and current == char:
            return index
    return -1


def _parse_key_path(text):
    """解析键名/表名（支持点分与引号包裹的键）。

    TOML 允许 ``a.b``、``[a . b]``、``"a.b"`` 与 ``'key with space'`` 等
    形式；这里把一段键文本拆成各级名称。裸键仍按 ``[A-Za-z0-9_-]`` 校验，
    引号键可以包含任意字符（包括点号与空格）。

    Args:
        text (str): 键文本，两端空白忽略。

    Returns:
        list[str]: 各级名称。

    Raises:
        TomlError: 键为空、裸键含非法字符或点号后缺少键。
    """
    parts = []
    index = 0
    length = len(text)
    while True:
        while index < length and text[index] in " \t":
            index += 1
        if index >= length:
            raise TomlError("empty key part")
        if text[index] == '"':
            part, index = _parse_basic_string(text, index)
        elif text[index] == "'":
            part, index = _parse_literal_string(text, index)
        else:
            start = index
            while index < length and text[index] not in ". \t":
                index += 1
            part = text[start:index]
            if not part or not _NAME_RE.match(part):
                raise TomlError("invalid key %r" % part)
        parts.append(part)
        while index < length and text[index] in " \t":
            index += 1
        if index >= length:
            return parts
        if text[index] != ".":
            raise TomlError("invalid key %r" % text.strip())
        index += 1


def _assign(target, parts, value, line, label="key"):
    """把值写入点分键路径，处理重复键与表/值冲突。

    Args:
        target (dict): 写入的顶层表。
        parts (list[str]): 点分键路径。
        value: 要写入的值。
        line (int): 所在行号，用于错误信息。
        label (str): 错误信息里的对象名（``key``/``inline table key``）。

    Raises:
        TomlError: 中间层与已有值冲突，或最终键重复。
    """
    current = target
    for part in parts[:-1]:
        if part not in current:
            current[part] = {}
        elif not isinstance(current[part], dict):
            raise TomlError("key conflicts with value: %s" % part, line)
        current = current[part]
    final = parts[-1]
    if final in current:
        raise TomlError("duplicate %s %r" % (label, final), line)
    current[final] = value


def _bracket_depth(text):
    """计算字符串之外的方括号/花括号嵌套深度。

    Args:
        text (str): 待扫描的文本。

    Returns:
        int: 未闭合的括号数量。
    """
    depth = 0
    for _index, char in _iter_unquoted(text):
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
    return depth


def _parse_basic_string(text, start=0):
    """解析双引号字符串。

    Args:
        text (str): 完整值文本。
        start (int): 起始双引号的下标。

    Returns:
        tuple: ``(解析结果, 结束位置)``。

    Raises:
        TomlError: 字符串未闭合或转义非法。
    """
    chars = []
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == '"':
            return "".join(chars), index + 1
        if char != "\\":
            chars.append(char)
            index += 1
            continue
        index += 1
        if index >= len(text):
            break
        escape = text[index]
        if escape == '"':
            chars.append('"')
        elif escape == "\\":
            chars.append("\\")
        elif escape == "b":
            chars.append("\b")
        elif escape == "t":
            chars.append("\t")
        elif escape == "n":
            chars.append("\n")
        elif escape == "f":
            chars.append("\f")
        elif escape == "r":
            chars.append("\r")
        elif escape in ("u", "U"):
            width = (UNICODE_ESCAPE_WIDTH if escape == "u"
                     else LONG_UNICODE_ESCAPE_WIDTH)
            raw = text[index + 1:index + 1 + width]
            if len(raw) != width:
                raise TomlError("truncated unicode escape")
            if not all(char in "0123456789abcdefABCDEF" for char in raw):
                raise TomlError("invalid unicode escape: \\%s%s" % (escape, raw))
            code = int(raw, 16)
            if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                # 代理区码点不是合法标量值。放进来以后，任何一次打印都会抛
                # UnicodeEncodeError——错误要在这里报，而不是在输出处崩。
                raise TomlError("invalid unicode escape: \\%s%s" % (escape, raw))
            chars.append(chr(code))
            index += width
        else:
            raise TomlError("invalid escape \\%s" % escape)
        index += 1
    raise TomlError("unterminated string")


def _parse_literal_string(text, start=0):
    """解析单引号字面量字符串。

    Args:
        text (str): 完整值文本。
        start (int): 起始单引号的下标。

    Returns:
        tuple: ``(解析结果, 结束位置)``。

    Raises:
        TomlError: 字符串未闭合。
    """
    index = text.find("'", start + 1)
    if index < 0:
        raise TomlError("unterminated literal string")
    return text[start + 1:index], index + 1


# 值嵌套的深度上限。配置文件里正常嵌套不会超过十几层；没有上限时，一份写坏的
# 配置会让解析器递归到 Python 的解释器上限，抛出的 RecursionError 带着整段
# traceback 冒到用户面前——那不是配置错误该有的样子。
MAX_DEPTH = 64


def _parse_array(text, depth=0):
    """解析数组值。

    Args:
        text (str): 以 ``[`` 开始、``]`` 结束的数组文本。
        depth (int): 当前嵌套深度。

    Returns:
        list: 解析后的数组元素。

    Raises:
        TomlError: 数组结构非法或嵌套过深。
    """
    if depth > MAX_DEPTH:
        raise TomlError("value nesting too deep (limit %d)" % MAX_DEPTH)
    if not text.startswith("[") or not text.endswith("]"):
        raise TomlError("invalid array")
    body = text[1:-1]
    items = []
    index = 0
    while True:
        while index < len(body) and body[index] in " \t\r\n":
            index += 1
        if index >= len(body):
            return items
        value, index = _parse_value_at(body, index, depth + 1)
        items.append(value)
        while index < len(body) and body[index] in " \t\r\n":
            index += 1
        if index >= len(body):
            return items
        if body[index] != ",":
            raise TomlError("expected ',' in array")
        index += 1


def _parse_inline_table(text, depth=0):
    """解析简单内联表。

    Args:
        text (str): 以 ``{`` 开始、``}`` 结束的内联表文本。
        depth (int): 当前嵌套深度。

    Returns:
        dict: 解析后的内联表。

    Raises:
        TomlError: 内联表结构非法或嵌套过深。
    """
    if depth > MAX_DEPTH:
        raise TomlError("value nesting too deep (limit %d)" % MAX_DEPTH)
    if not text.startswith("{") or not text.endswith("}"):
        raise TomlError("invalid inline table")
    body = text[1:-1]
    if "\n" in body or "\r" in body:
        # TOML 1.0 要求行内表写在同一行；跨行写法是常见的手误，不能静默接受。
        raise TomlError("inline table must be on a single line")
    body = body.strip()
    if not body:
        return {}
    result = {}
    index = 0
    while True:
        while index < len(body) and body[index] in " \t":
            index += 1
        if index >= len(body):
            return result
        equals = _find_unquoted(body, "=", index)
        if equals < 0:
            raise TomlError("expected '=' in inline table")
        try:
            key_parts = _parse_key_path(body[index:equals].strip())
        except TomlError as exc:
            raise TomlError(exc.message)
        index = equals + 1
        value, index = _parse_value_at(body, index, depth + 1)
        # 行号由外层 loads() 统一补上（行内表本身可能来自续行）。
        _assign(result, key_parts, value, None, label="inline table key")
        while index < len(body) and body[index] in " \t":
            index += 1
        if index >= len(body):
            return result
        if body[index] != ",":
            raise TomlError("expected ',' in inline table")
        index += 1
        probe = index
        while probe < len(body) and body[probe] in " \t":
            probe += 1
        if probe >= len(body):
            raise TomlError("trailing comma in inline table")


def _parse_number(token):
    """解析 TOML 数字字面量。

    支持十进制/十六进制/八进制/二进制整数（可带下划线分隔）、浮点与
    ``inf``/``nan``；前导零等非法整数形态抛 :class:`TomlError`。

    Args:
        token (str): 值 token。

    Returns:
        int | float | None: 解析结果；不是数字字面量时返回 None。

    Raises:
        TomlError: 整数形态非法（如前导零、进制前缀后没有数字）。
    """
    sign = 1
    body = token
    if body.startswith("+"):
        body = body[1:]
    elif body.startswith("-"):
        sign = -1
        body = body[1:]
    lowered = body.lower()
    for prefix, base in (("0x", 16), ("0o", 8), ("0b", 2)):
        if lowered.startswith(prefix):
            digits = body[2:].replace("_", "")
            try:
                return sign * int(digits, base)
            except ValueError:
                raise TomlError("invalid integer literal %r" % token)
    if _DEC_INT_RE.match(token):
        digits = body.replace("_", "")
        if len(digits) > 1 and digits.startswith("0"):
            raise TomlError("invalid integer literal %r (leading zero)"
                            % token)
        return sign * int(digits, 10)
    if _FLOAT_RE.match(token):
        return float(body.replace("_", "")) * sign
    if lowered.startswith(("0x", "0o", "0b")):
        raise TomlError("invalid integer literal %r" % token)
    return None


def _parse_value_at(text, index, depth=0):
    """从指定位置解析一个 TOML 值。

    Args:
        text (str): 完整值文本。
        index (int): 值的起始下标。
        depth (int): 当前嵌套深度。

    Returns:
        tuple: ``(值, 结束位置)``。

    Raises:
        TomlError: 值缺失或不受支持。
    """
    while index < len(text) and text[index] in " \t\r\n":
        index += 1
    if index >= len(text):
        raise TomlError("missing value")
    char = text[index]
    if char == '"':
        return _parse_basic_string(text, index)
    if char == "'":
        return _parse_literal_string(text, index)
    if char == "[":
        end = _scan_balanced(text, index, '[', ']', 'unterminated array')
        return _parse_array(text[index:end + 1], depth), end + 1
    if char == "{":
        end = _scan_balanced(text, index, '{', '}', 'unterminated inline table')
        return _parse_inline_table(text[index:end + 1], depth), end + 1
    start = index
    while index < len(text) and text[index] not in ",]} \t\r\n":
        index += 1
    token = text[start:index]
    if token == "true":
        return True, index
    if token == "false":
        return False, index
    number = _parse_number(token)
    if number is not None:
        if isinstance(number, int) and not -(2 ** 63) <= number < 2 ** 63:
            raise TomlError("integer out of 64-bit range: %s" % token[:20])
        return number, index
    raise TomlError("unsupported value %r" % token)


def _scan_balanced(text, start, opening, closing, error):
    """跳到与起始括号匹配的结束位置。

    数组与内联表的扫描逻辑完全一样，只有括号字符和错误信息不同；引号状态机
    也复用 ``_iter_unquoted``，不在第二处维护。

    Args:
        text (str): 完整文本。
        start (int): 起始开括号的下标。
        opening (str): 开括号字符。
        closing (str): 闭括号字符。
        error (str): 文本提前结束时抛出的错误信息。

    Returns:
        int: 匹配的闭括号下标。

    Raises:
        TomlError: 括号没有闭合。
    """
    depth = 0
    for index, char in _iter_unquoted(text):
        if index < start:
            continue
        if char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index
    raise TomlError(error)


def _parse_value(text):
    """解析完整的单个 TOML 值。

    Args:
        text (str): 值文本，两端空白已去掉。

    Returns:
        解析后的值。

    Raises:
        TomlError: 值非法或后面有多余字符。
    """
    value, end = _parse_value_at(text, 0, 0)
    if text[end:].strip():
        raise TomlError("unexpected trailing characters")
    return value


def _table(root, path, line):
    """按点分表名创建或返回嵌套表。

    Args:
        root (dict): 根表。
        path (list[str]): 点分表名拆分后的各级名称。
        line (int): 表头所在行号，用于错误信息。

    Returns:
        dict: 表头对应层级的表。

    Raises:
        TomlError: 表名与已有值冲突。
    """
    current = root
    for part in path:
        if part not in current:
            current[part] = {}
        elif not isinstance(current[part], dict):
            raise TomlError("table conflicts with value: %s" % part, line)
        current = current[part]
    return current


def loads(text):
    """解析 TOML 子集并返回字典。

    Args:
        text (str): TOML 文本。

    Returns:
        dict: 解析后的表。

    Raises:
        TomlError: 语法非法、重复键/表头或表冲突；消息带出错行号。
    """
    if text.startswith("\ufeff"):
        # 直接调用 loads 传入带 BOM 的文本时也容忍；行号不受影响。
        text = text[1:]
    root = {}
    current = root
    current_path: list[str] = []
    explicit_tables = set()
    # 行内表是不可变命名空间：赋值为行内表后，不能再通过表头往里追加
    # （[a] / [a.b] 都非法）。点分键创建的表允许用表头声明其子表，但不能
    # 用表头重新定义该表本身，因此单独记录。
    inline_tables = set()
    dotted_tables = set()
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        lineno = index + 1
        line = _strip_comment(lines[index]).strip()
        index += 1
        if not line:
            continue
        if line.startswith("["):
            if not line.endswith("]"):
                raise TomlError("unterminated table header", lineno)
            name = line[1:-1].strip()
            if not name:
                raise TomlError("empty table name", lineno)
            try:
                path = _parse_key_path(name)
            except TomlError as exc:
                if exc.line is None:
                    raise TomlError(exc.message, lineno)
                raise
            marker = tuple(path)
            if marker in explicit_tables:
                raise TomlError(
                    "duplicate table definition: %s" % ".".join(path), lineno)
            for length in range(1, len(marker) + 1):
                if marker[:length] in inline_tables:
                    raise TomlError(
                        "cannot extend inline table: %s"
                        % ".".join(marker[:length]), lineno)
            if marker in dotted_tables:
                raise TomlError(
                    "cannot redefine table created by dotted key: %s"
                    % ".".join(path), lineno)
            current = _table(root, path, lineno)
            explicit_tables.add(marker)
            current_path = list(path)
            continue
        try:
            key, raw_value = _split_key_value(line)
            parts = _parse_key_path(key)
        except TomlError as exc:
            if exc.line is None:
                raise TomlError(exc.message, lineno)
            raise
        while _bracket_depth(raw_value) > 0 and index < len(lines):
            # 多行数组/行内表续行：保留换行符，行内表才能拒绝跨行写法。
            raw_value += "\n" + _strip_comment(lines[index]).strip()
            index += 1
        try:
            value = _parse_value(raw_value)
        except TomlError as exc:
            if exc.line is None:
                raise TomlError(exc.message, lineno)
            raise
        _assign(current, parts, value, lineno)
        absolute = tuple(current_path) + tuple(parts)
        if len(parts) > 1:
            # 点分键创建的中间层不能再被显式表头重新定义。
            for length in range(1, len(absolute)):
                dotted_tables.add(absolute[:length])
        if isinstance(value, dict):
            # 行内表整棵子树冻结（含嵌套子表），表头只能声明兄弟表。
            inline_tables.add(absolute)
    return root


def load_file(path):
    """读取并解析 UTF-8 TOML 文件（容忍可选的 UTF-8 BOM）。

    Windows 编辑器（记事本等）常给配置加 BOM。``utf-8-sig`` 在有 BOM 时
    剥掉它、没有时按普通 UTF-8 解码，因此带/不带 BOM 的配置解析结果一致。

    Args:
        path (str): 文件路径。

    Returns:
        dict: 解析后的表。

    Raises:
        TomlError: 文件不是 UTF-8 或 TOML 语法非法。
        OSError: 文件无法读取。
    """
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    except UnicodeDecodeError as exc:
        raise TomlError("invalid UTF-8: %s" % exc)
    return loads(text)
