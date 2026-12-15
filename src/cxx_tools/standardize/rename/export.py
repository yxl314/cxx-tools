# -*- coding: utf-8 -*-
"""全量导出 clang-tidy 的命名修复。

每个 TU 只读跑一次 clang-tidy，把 fix-it 写到各自的 YAML。源树全程只读：
真正的写入在合并阶段之后统一做，这样多个 TU 的补丁可以先去重、查冲突、
再换算终名。
"""

import os
import re

from cxx_tools.common.compile_db.tidy import (
    TIDY_PARSE_FAILURE_MARKERS)
from cxx_tools.common.exit_codes import (EXIT_CANNOT_EXECUTE,
                                         EXIT_COMMAND_MISSING, EXIT_TIMEOUT)
from cxx_tools.common.process import run_command

from ..errors import StandardizeError
from ..yaml_scalar import decode_scalar


_DIAG_NAME = re.compile(
    r"^[ \t]*-[ \t]*DiagnosticName:[ \t]*(?P<name>\S+)[ \t]*$")
_MESSAGE = re.compile(r"^[ \t]*Message:[ \t]*(?P<text>.*?)[ \t]*$")
# clang-tidy 的 YAML 只给"需要引号"的标量加引号：相对路径 main.cpp、
# ../Foo/Bar.cpp 都是裸值。这里两种都认，不能只认带单引号的形式。
_REPLACEMENT_FILE = re.compile(
    r"^[ \t]*-[ \t]*FilePath:[ \t]*(?P<text>.*?)[ \t]*$")
_REPLACEMENT_OFFSET = re.compile(r"^[ \t]+Offset:[ \t]*(?P<value>\d+)[ \t]*$")
_REPLACEMENT_LENGTH = re.compile(r"^[ \t]+Length:[ \t]*(?P<value>\d+)[ \t]*$")
_REPLACEMENT_TEXT = re.compile(
    r"^[ \t]+ReplacementText:[ \t]*(?P<text>.*?)[ \t]*$")

# 命名修复的替换文本永远是单个标识符；出现 YAML 块标量说明不是我们能安全
# 解析的形状（多行插入的代码），直接拒绝而不是猜。
_BLOCK_SCALARS = ("|", ">", "|-", ">-", "|+", ">+")

# clang-tidy 对解析失败的 TU 会打印这类诊断；这种 TU 的引用点没有补丁，
# 继续做就是半截改名。
# 消息形如 "invalid case style for member 'm_amount'"；kind 用于知道哪些
# 替换是宏（宏需要额外的预处理残留扫描）。
_KIND_RE = re.compile(r"^invalid .*? for (?P<kind>.+?) '(?P<name>.*)'$")


class RawFix(object):
    """clang-tidy 导出的一条命名替换。

    Attributes:
        kind (str | None): 诊断里的 kind 描述（如 ``member``）；解析不出
            时为 None。
        path (str): 被替换的文件（clang-tidy 的原始拼写）。
        offset (int): 字节偏移。
        length (int): 字节长度。
        text (str): clang-tidy 给出的替换文本（可能是"标记 + 旧名字"）。
        tu (str): 产生这条替换的翻译单元。
        group (int): 诊断序号；同一个符号的声明与引用共用它。
    """

    __slots__ = ("kind", "path", "offset", "length", "text", "tu", "group")

    def __init__(self, kind, path, offset, length, text, tu, group=0):
        """初始化。

        Args:
            kind (str | None): kind 描述。
            path (str): 文件路径。
            offset (int): 字节偏移。
            length (int): 字节长度。
            text (str): 替换文本。
            tu (str): 翻译单元。
            group (int): 诊断序号。
        """
        self.kind = kind
        self.path = path
        self.offset = offset
        self.length = length
        self.text = text
        self.tu = tu
        self.group = group

    def __repr__(self):
        """返回调试用表示。

        Returns:
            str: 形如 ``RawFix(member, /a.h, 12, 8, t_m_x)``。
        """
        return "RawFix({0}, {1}, {2}, {3}, {4})".format(
            self.kind, self.path, self.offset, self.length, self.text)


def _scalar(text):
    """还原 YAML 标量：识别单/双引号并还原常见转义。

    clang-tidy 的 fix YAML 由 ``llvm::yaml`` 生成，只在必须加引号时加引号。
    **路径含非 ASCII 字符（中文目录）时输出的是双引号标量**，只脱单引号会
    把引号留在路径里，之后按相对路径拼到编译数据库目录上，报出一条读不到
    文件的致命错误。解码规则与 tidy 修复合并共用同一份实现，避免两条路对
    同一份 YAML 得出不同结论。

    Args:
        text (str): YAML 里的原始值（可能带单/双引号，也可能裸值）。

    Returns:
        str: 还原后的文本。
    """
    return decode_scalar(text)


def _kind_of(message):
    """从诊断消息里提取 kind 描述。

    Args:
        message (str): 诊断消息。

    Returns:
        str | None: kind 描述；不是命名风格诊断时为 None。
    """
    match = _KIND_RE.match(message)
    return None if match is None else match.group("kind")


def parse_fixes(path, tu):
    """解析一个 fix YAML 里的命名替换。

    只认 clang-tidy 导出的固定形状：``DiagnosticName`` / ``Message`` /
    ``FilePath`` / ``Offset`` / ``Length`` / ``ReplacementText`` 各占一行。
    命名修复的替换文本是单个标识符，不需要完整 YAML 解析。

    Args:
        path (str): fix YAML 路径。
        tu (str): 产生该 YAML 的翻译单元。

    Returns:
        list[RawFix]: 替换列表；文件不存在时为空。

    Raises:
        StandardizeError: 文件里的替换文本是多行块标量，形状不受支持。
    """
    if not os.path.isfile(path):
        return []
    fixes = []
    diagnostic = None
    kind = None
    current = {}
    group = -1
    with open(path, "r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            match = _DIAG_NAME.match(line.rstrip("\r\n"))
            if match is not None:
                diagnostic = match.group("name")
                kind = None
                current = {}
                group += 1
                continue
            if diagnostic != "readability-identifier-naming":
                continue
            match = _MESSAGE.match(line.rstrip("\r\n"))
            if match is not None:
                kind = _kind_of(_scalar(match.group("text")))
                continue
            match = _REPLACEMENT_FILE.match(line.rstrip("\r\n"))
            if match is not None:
                current["path"] = _scalar(match.group("text"))
                continue
            match = _REPLACEMENT_OFFSET.match(line)
            if match is not None:
                current["offset"] = int(match.group("value"))
                continue
            match = _REPLACEMENT_LENGTH.match(line)
            if match is not None:
                current["length"] = int(match.group("value"))
                continue
            match = _REPLACEMENT_TEXT.match(line.rstrip("\r\n"))
            if match is not None:
                text = match.group("text")
                if text in _BLOCK_SCALARS:
                    raise StandardizeError(
                        "unsupported multi-line replacement in {0}; rename "
                        "only accepts identifier fixes".format(path))
                fixes.append(RawFix(kind, current.get("path", ""),
                                    current.get("offset", -1),
                                    current.get("length", -1),
                                    _scalar(text), tu, group))
                current = {}
    return fixes


def _is_real_failure(result):
    """判断 clang-tidy 这次执行是否算失败。

    ``WarningsAsErrors`` 可能让返回码非零，但补丁仍然有效；只有解析/执行
    失败才不能继续。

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


def export_one(tidy, database, header_filter, config_path, tu, fixes_path):
    """导出一个 TU 的命名修复。

    Args:
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库所在目录。
        header_filter (str): 头文件过滤正则。
        config_path (str): 派生配置路径。
        tu (str): 翻译单元路径。
        fixes_path (str): fix YAML 输出路径。

    Returns:
        list[RawFix]: 该 TU 的替换列表。

    Raises:
        StandardizeError: clang-tidy 执行失败或 TU 解析失败。
    """
    result = run_command(
        [tidy, "--config-file=" + config_path,
         "--header-filter=" + header_filter,
         "--export-fixes=" + fixes_path, "-p", database, tu])
    if _is_real_failure(result):
        output = (result.stderr or result.stdout or "").strip()
        first = output.splitlines()[0] if output else "exit code {0}".format(
            result.returncode)
        raise StandardizeError(
            "clang-tidy failed for {0}: {1}".format(tu, first))
    return parse_fixes(fixes_path, tu)
