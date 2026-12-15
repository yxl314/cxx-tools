# -*- coding: utf-8 -*-
"""PMD CPD 重复代码检查。

优先请求 PMD 的结构化 XML 输出（``-f xml``）并解析重复组（每组含
``lines``、``tokens`` 与带文件和起始行的 ``occurrences``）；XML 不可解析时
回退到锚定的文本格式解析（逐行匹配 ``Found a N line (M tokens) duplication
in the following files:`` 与 ``Starting at line X of Y``）。任何位置出现
``Found a`` 子串都不构成判定依据。

判定依据是"解析出的重复组数量 + PMD 退出码"：命令失败、输出无法识别或
PMD 没有分析任何文件时记"未判定"并让检查失败（不能把"没分析"说成"没重复"）；
只有解析成功且组数为 0 才算通过。

报告自动写盘：头部摘要（重复组数、最大 tokens/行、涉及文件），正文按 tokens
降序、lines 降序排列重复组及 occurrences，末尾附原始 PMD 输出。
:attr:`CheckResult.details` 保存同一份结果的结构化 JSON。
"""

import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from shutil import which

from ...common import host
from ...common.pathmatch import ExcludeMatcher
from ...common.paths import ensure_dir
from ...common.process import CommandResult, run_command
from ..config.model import Config
from ..config.validate import check_write_file
from ..report import error_result
from ..sources import iter_sources
from ..types import CheckResult

_MISSING_PMD = ("未找到 pmd；CPD 需要 PMD（依赖 Java）。安装 pmd-bin 后把 pmd 加入 PATH；"
                "Windows 上还需要把 java 加入 PATH")

_MISSING_JAVA = ("已找到 pmd，但未找到 java：pmd 的启动脚本要求 java 在 PATH 中。"
                 "请安装 JRE 并把 java 加入 PATH")

_MISSING_MESSAGES = {"pmd": _MISSING_PMD, "java": _MISSING_JAVA}

# PMD 的"发现违规"退出码。PMD 7 命令行带 ``--no-fail-on-violation``，重复组由
# 解析结果决定门禁；PMD 6 没有该选项（发现重复时退出码就是 4），仍识别该
# 退出码，避免把"确实发现了重复"误报成命令失败。
_VIOLATION_EXIT = 4

# PMD 7.3+ 的"可恢复错误"退出码：部分文件词法/解析失败（例如源码编码损坏）
# 时 PMD 仍写出报告（含已发现的重复组）并以 5 退出。它表示"结果可能不完整"，
# 不是命令失败：按解析出的重复组判定门禁，同时在报告/摘要里记 WARNING。
_RECOVERABLE_EXIT = 5

# PMD 版本探测：7.x 的 ``pmd --version`` 输出 ``PMD <major>.<minor>...``；
# 6.x 的 POSIX 启动脚本把第一个参数当应用名，``--version`` 不会被当作参数
# （直接报错），因此探测失败时再用 ``pmd cpd --help`` 的用法行区分：6.x 是
# Apache Commons CLI 的 ``Usage: cpd [options]``，7.x 是 picocli 的
# ``Usage: pmd cpd ...``。都识别不了时按 7.x 处理（当前主流程）。
_PMD_VERSION = re.compile(r"PMD\s+(\d+)\.")
_PMD6_HELP = re.compile(r"^Usage:\s*cpd\s+\[options\]", re.MULTILINE)
_PMD7_HELP = re.compile(r"^Usage:\s*pmd cpd\b", re.MULTILINE)

# 文本回退解析只接受 PMD 文本渲染器的固定锚点：行首 + 完整句式。重复代码
# 片段里出现同样的字样时，只要行首不是句式开头就不会被当成组头。
_TEXT_GROUP = re.compile(
    r"^Found a (\d+) lines? \((\d+) tokens?\) duplication in the following "
    r"files:\s*$")
_TEXT_OCCURRENCE = re.compile(r"^Starting at line (\d+) of (.+?)\s*$")

# 部分 PMD 版本在没有可分析文件时会打印该诊断；PMD 7 改为在 XML 报告根下
# 列出输入文件（数量为 0 即没有分析任何文件）。
_NO_INPUT = re.compile(r"^\s*No files to analyze\b", re.IGNORECASE | re.MULTILINE)
_NO_DUPLICATES = re.compile(r"^\s*No duplicates found\.?\s*$",
                            re.IGNORECASE | re.MULTILINE)

# 摘要里最多列出几个涉及文件；再多只给数量并写"等"。
_MAX_SUMMARY_FILES = 5

_PARSE_MODE_LABELS = {
    "xml": "PMD XML 结构化输出",
    "text": "PMD 文本输出（锚定回退解析）",
    "none": "无法识别",
}


@dataclass(frozen=True)
class DuplicateOccurrence:
    """重复组中的一个出现位置。

    Attributes:
        file (str): PMD 报告中的文件路径（通常是绝对路径）。
        start_line (int): 该片段在文件中的起始行号（从 1 开始）。
    """

    file: str
    start_line: int


@dataclass(frozen=True)
class DuplicateGroup:
    """一组重复代码。

    Attributes:
        lines (int): 重复片段的行数。
        tokens (int): 重复片段的 token 数。
        occurrences (tuple[DuplicateOccurrence, ...]): 参与本组的出现位置，
            按 ``(file, start_line)`` 排序；解析不到位置时为空。
    """

    lines: int
    tokens: int
    occurrences: tuple[DuplicateOccurrence, ...] = ()


@dataclass(frozen=True)
class _Assessment:
    """对一次 PMD 运行的判定中间结果。

    Attributes:
        groups (tuple[DuplicateGroup, ...]): 解析出的重复组（已按规模排序）。
        parse_mode (str): ``xml`` / ``text`` / ``none``。
        analyzed_files (int | None): PMD 报告中被分析的文件数；None 表示
            当前输出格式不提供该信息。
        command_failed (bool): 命令以非"发现违规/可恢复错误"的非零码结束。
        no_input (bool): 能确定 PMD 没有分析任何文件。
        unparsed (bool): 输出无法识别为任何已知的 CPD 报告格式。
        violation_exit (bool): 退出码为 PMD 的"发现违规"码 4。
        recoverable_error (bool): 退出码为 PMD 7.3+ 的"可恢复错误"码 5
            （部分文件未能分析，已解析结果可能不完整）。
    """

    groups: tuple[DuplicateGroup, ...]
    parse_mode: str
    analyzed_files: int | None
    command_failed: bool
    no_input: bool
    unparsed: bool
    violation_exit: bool
    recoverable_error: bool


def _launcher_needs_java(pmd: str) -> bool:
    """判断 pmd 是否是需要 java 在 PATH 中的启动脚本。

    Windows 上 PMD 发行版的 ``pmd.bat`` 用 ``java -version`` 探测解释器，
    只认 PATH，不读 ``JAVA_HOME``；这类启动器缺 java 时直接退出 2。POSIX
    上 npm 版 pmd-bin 自带 JRE，不要求 PATH 中有 java，因此不做这个判断。
    Windows 上原生 ``pmd.exe`` 包装器不经过这个启动脚本，也不要求 PATH java。

    Args:
        pmd (str): ``which("pmd")`` 找到的路径。

    Returns:
        bool: 需要 java 在 PATH 中时返回 True。
    """
    if not host.is_windows():
        return False
    return os.path.basename(str(pmd)).lower().endswith((".bat", ".cmd"))


def missing_tool() -> str | None:
    """返回 CPD 当前缺少的必需外部工具名；依赖齐全时返回 None。

    判定顺序：先 pmd；pmd 是 Windows 的 ``.bat``/``.cmd`` 启动器时再要求
    PATH 中有 java。预检（注册表的可选工具提示）与运行期（:func:`unavailable_reason`）
    都走这同一份判断，避免两处结论相反。

    Returns:
        str | None: ``"pmd"``、``"java"`` 或 None。
    """
    pmd = which("pmd")
    if pmd is None:
        return "pmd"
    if _launcher_needs_java(pmd) and which("java") is None:
        return "java"
    return None


def unavailable_reason() -> str | None:
    """返回"本机现在跑不了 CPD"的明确原因；可以跑时返回 None。

    与构建型检查不同，CPD 本身跨平台可用：缺的只是外部依赖（pmd、
    java）。这里把缺件收成一份原因，运行期据此返回 SKIPPED；预检的可选
    工具提示读 :func:`missing_tool`，与这里同一套判断。

    Returns:
        str | None: 缺件时返回原因，否则返回 None。
    """
    return _MISSING_MESSAGES.get(missing_tool())


def _local_name(tag: str) -> str:
    """去掉 XML 标签的命名空间前缀。

    PMD 7 的 CPD 报告根节点带默认命名空间（``https://pmd-code.org/schema/
    cpd-report``），ElementTree 给出的标签形如 ``{uri}duplication``。

    Args:
        tag (str): ElementTree 的标签名。

    Returns:
        str: 去掉命名空间后的本地名。
    """
    if "}" in tag:
        tag = tag.rsplit("}", 1)[1]
    return tag.rsplit(":", 1)[-1]


def _int_attr(node: ET.Element, name: str) -> int | None:
    """读取元素上的非负整数属性。

    只接受 cpd-report schema 里的属性名；读不到合法值就返回 None，由调用方
    按"格式变化"显式失败，而不是猜测或补默认值。

    Args:
        node (ET.Element): XML 元素。
        name (str): 属性名。

    Returns:
        int | None: 非负整数；属性缺失或不是合法整数时返回 None。
    """
    value = node.get(name)
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _make_group(lines: int, tokens: int,
                occurrences: list[DuplicateOccurrence]) -> DuplicateGroup:
    """构造重复组，并把 occurrences 规范化为按 (file, start_line) 排序。

    Args:
        lines (int): 行数。
        tokens (int): token 数。
        occurrences (list[DuplicateOccurrence]): 解析出的出现位置。

    Returns:
        DuplicateGroup: 规范化后的重复组。
    """
    ordered = tuple(sorted(occurrences, key=lambda item: (item.file, item.start_line)))
    return DuplicateGroup(lines=lines, tokens=tokens, occurrences=ordered)


def _parse_xml_report(text: str) -> tuple[list[DuplicateGroup], int | None] | None:
    """解析 PMD CPD 的 XML 报告。

    兼容带默认命名空间的 PMD 7 报告与旧版（PMD 6）无命名空间报告；只把
    ``<duplication>`` 的直接子 ``<file>`` 当作出现位置，根节点下的
    ``<file>`` 是被分析文件清单，不能混进 occurrences。

    Args:
        text (str): PMD 的 stdout。

    Returns:
        tuple[list[DuplicateGroup], int | None] | None: ``(重复组, 被分析文件数
        或 None)``；``None`` 表示这段文本不是可识别的 CPD XML 报告（调用方
        回退文本解析）。
    """
    if not text.strip():
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if _local_name(root.tag) != "pmd-cpd":
        return None
    listed_files = [node for node in root if _local_name(node.tag) == "file"]
    # PMD 7 的 cpd-report schema 在根下列出全部被分析文件，因此"0 个文件"
    # 就等价于"没有分析任何文件"；旧版 XML 没有这份清单，无法据此区分。
    if listed_files or root.get("version") is not None:
        analyzed: int | None = len(listed_files)
    else:
        analyzed = None
    groups: list[DuplicateGroup] = []
    for node in root:
        if _local_name(node.tag) != "duplication":
            continue
        lines = _int_attr(node, "lines")
        tokens = _int_attr(node, "tokens")
        if lines is None or tokens is None:
            # 结构变化：不要静默丢掉一组"看起来有但读不出规模"的重复。
            return None
        occurrences: list[DuplicateOccurrence] = []
        for item in node:
            if _local_name(item.tag) != "file":
                continue
            path = item.get("path")
            start_line = _int_attr(item, "line")
            if path is None or start_line is None:
                return None
            occurrences.append(DuplicateOccurrence(file=path, start_line=start_line))
        groups.append(_make_group(lines, tokens, occurrences))
    return groups, analyzed


def _parse_text_report(text: str) -> list[DuplicateGroup]:
    """按锚定的 PMD 文本格式解析重复组（XML 不可解析时的回退）。

    只把"行首完整句式 + 下一行就是 occurrences"的行当作组头：PMD 文本
    渲染器在组头行之后固定输出 ``Starting at line X of Y``，而重复代码片段
    里恰好有同字样的一行后面通常是代码，不能当成新的重复组。正文（代码
    片段）里任意位置出现同样字样都不构成重复证据。

    Args:
        text (str): PMD 的合并输出（stdout + stderr）。

    Returns:
        list[DuplicateGroup]: 解析出的重复组；没有匹配到组头时返回空列表。
    """
    lines = text.splitlines()
    groups: list[DuplicateGroup] = []
    index = 0
    while index < len(lines):
        header = _TEXT_GROUP.match(lines[index])
        if header is None:
            index += 1
            continue
        occurrences: list[DuplicateOccurrence] = []
        probe = index + 1
        while probe < len(lines):
            found = _TEXT_OCCURRENCE.match(lines[probe])
            if found is None:
                break
            occurrences.append(DuplicateOccurrence(
                file=found.group(2).strip(), start_line=int(found.group(1))))
            probe += 1
        if not occurrences:
            # 组头句式后面必须紧跟 occurrences；否则这是重复代码片段里
            # 恰好行首相同的文本，不是新的重复组（避免虚增组数）。
            index += 1
            continue
        groups.append(_make_group(int(header.group(1)), int(header.group(2)),
                                  occurrences))
        index = probe
    return groups


def _try_xml_report(result: CommandResult) -> tuple[list[DuplicateGroup], int | None] | None:
    """尝试把命令输出解析成 CPD XML 报告。

    正常情况下 XML 在 stdout；个别包装脚本可能把它写到 stderr，因此 stdout
    为空时再把合并输出当作候选，避免把带告警的 stdout 直接混进 XML。

    Args:
        result (CommandResult): 命令结果。

    Returns:
        tuple[list[DuplicateGroup], int | None] | None: 解析结果或 None。
    """
    candidates = []
    if result.stdout.strip():
        candidates.append(result.stdout)
    elif result.output.strip():
        candidates.append(result.output)
    for candidate in candidates:
        parsed = _parse_xml_report(candidate)
        if parsed is not None:
            return parsed
    return None


def _sort_groups(groups: list[DuplicateGroup]) -> list[DuplicateGroup]:
    """按 tokens 降序、lines 降序排序重复组。

    规模相同的组再按第一个出现位置（文件路径、起始行）稳定排序，保证报告
    顺序可复现。

    Args:
        groups (list[DuplicateGroup]): 未排序的重复组。

    Returns:
        list[DuplicateGroup]: 排序后的重复组。
    """

    def key(group: DuplicateGroup):
        first = group.occurrences[0] if group.occurrences else None
        position = (first.file, first.start_line) if first is not None else ("", -1)
        return (-group.tokens, -group.lines, position, len(group.occurrences))

    return sorted(groups, key=key)


def _assess(result: CommandResult) -> _Assessment:
    """把一次 PMD 运行结果判定为结构化结论。

    Args:
        result (CommandResult): 命令结果。

    Returns:
        _Assessment: 判定中间结果；重复组已排序。
    """
    text = result.output
    parsed_xml = _try_xml_report(result)
    no_input = bool(_NO_INPUT.search(text))
    if parsed_xml is not None:
        groups, analyzed = parsed_xml
        parse_mode = "xml"
        unparsed = False
        # PMD 7 的 cpd-report schema 在根下列出被分析文件；清单为空表示
        # 没有分析任何文件（旧版报告没有清单，analyzed 为 None）。
        if analyzed == 0:
            no_input = True
    else:
        groups = _parse_text_report(text)
        analyzed = None
        if groups:
            parse_mode = "text"
            unparsed = False
        elif no_input or _NO_DUPLICATES.search(text):
            # 明确的"没有重复"标记：解析成功且组数为 0。
            parse_mode = "text"
            unparsed = False
        else:
            # 空输出或任意无法识别的输出：不能猜成"没有重复"。
            parse_mode = "none"
            unparsed = True
    # 有重复组就证明 PMD 确实分析过文件，此时"无输入"诊断不成立。
    no_input = no_input and not groups
    # 退出码 4（发现违规）与 5（可恢复错误，PMD 7.3+）都不是"命令失败"：
    # 前者由解析结果决定门禁，后者保留已解析结果并记 WARNING。
    command_failed = not result.ok and result.returncode not in (
        _VIOLATION_EXIT, _RECOVERABLE_EXIT)
    return _Assessment(
        groups=tuple(_sort_groups(groups)),
        parse_mode=parse_mode,
        analyzed_files=analyzed,
        command_failed=command_failed,
        no_input=no_input,
        unparsed=unparsed,
        violation_exit=result.returncode == _VIOLATION_EXIT,
        recoverable_error=result.returncode == _RECOVERABLE_EXIT)


def _display_path(path: str, root: Path) -> str:
    """把 PMD 报告里的文件路径转成便于阅读的形式。

    能相对项目根时用相对路径（统一用 ``/``），否则保留原始绝对路径。

    Args:
        path (str): PMD 报告中的文件路径。
        root (Path): 项目根目录。

    Returns:
        str: 展示用路径。
    """
    native = Path(path)
    if not native.is_absolute():
        return path.replace("\\", "/")
    try:
        relative = native.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return str(native).replace("\\", "/")
    return str(relative).replace("\\", "/")


def _group_files(groups: tuple[DuplicateGroup, ...], root: Path) -> list[str]:
    """返回所有重复组涉及的文件（展示路径，去重排序）。

    Args:
        groups (tuple[DuplicateGroup, ...]): 重复组。
        root (Path): 项目根目录。

    Returns:
        list[str]: 去重排序后的展示路径。
    """
    return sorted({_display_path(item.file, root)
                   for group in groups for item in group.occurrences})


def _summary_line(assessment: _Assessment, result: CommandResult,
                  root: Path) -> tuple[str, bool | None]:
    """生成一行摘要，并给出结构性判定（True/False/None=未判定）。

    Args:
        assessment (_Assessment): 判定中间结果。
        result (CommandResult): 命令结果。
        root (Path): 项目根目录。

    Returns:
        tuple[str, bool | None]: (摘要, 是否发现重复；None 表示未判定)。
    """
    if assessment.command_failed:
        return ("PMD 命令失败（退出码={0}），重复组未判定".format(result.returncode),
                None)
    if assessment.unparsed:
        return ("PMD 输出无法解析（退出码={0}），重复组未判定".format(result.returncode),
                None)
    if assessment.no_input:
        return ("PMD 未分析任何文件（退出码={0}），重复组未判定".format(result.returncode),
                None)
    if assessment.violation_exit and not assessment.groups:
        return ("PMD 退出码=4（发现违规）但未解析到重复组，未判定", None)
    warning = ""
    if assessment.recoverable_error:
        warning = ("；WARNING: PMD 报告可恢复错误（退出码 5，PMD 7.3+ "
                   "部分文件未能分析），重复结果可能不完整；"
                   "请检查 PMD 报告与源码编码")
    groups = assessment.groups
    if not groups:
        return ("重复组=0，最大=0 tokens / 0 行，涉及文件=0（无重复代码）"
                + warning, False)
    largest = groups[0]
    files = _group_files(groups, root)
    detail = ""
    if files:
        shown = "、".join(files[:_MAX_SUMMARY_FILES])
        if len(files) > _MAX_SUMMARY_FILES:
            shown += " 等"
        detail = "（{0}）".format(shown)
    return ("重复组={0}，最大={1} tokens / {2} 行，涉及文件={3}{4}{5}".format(
        len(groups), largest.tokens, largest.lines, len(files), detail,
        warning), True)


def _details_json(assessment: _Assessment, result: CommandResult,
                  duplicate: bool | None, root: Path) -> str:
    """把结构化判定结果序列化为 JSON，写入 CheckResult.details。

    Args:
        assessment (_Assessment): 判定中间结果。
        result (CommandResult): 命令结果。
        duplicate (bool | None): 结构性判定；None 表示未判定。
        root (Path): 项目根目录。

    Returns:
        str: JSON 文本（含 groups/occurrences/parse_mode/returncode 等）。
    """
    groups = assessment.groups
    largest = groups[0] if groups else None
    data = {
        "duplicate": duplicate,
        "duplicate_groups": len(groups),
        "max_tokens": largest.tokens if largest is not None else 0,
        "max_lines": largest.lines if largest is not None else 0,
        "files": _group_files(groups, root),
        "parse_mode": assessment.parse_mode,
        "returncode": result.returncode,
        "command_failed": assessment.command_failed,
        "unparsed": assessment.unparsed,
        "no_input": assessment.no_input,
        "recoverable_error": assessment.recoverable_error,
        "analyzed_files": assessment.analyzed_files,
        "groups": [
            {
                "lines": group.lines,
                "tokens": group.tokens,
                "occurrences": [
                    {"file": _display_path(item.file, root),
                     "start_line": item.start_line}
                    for item in group.occurrences
                ],
            }
            for group in groups
        ],
    }
    return json.dumps(data, ensure_ascii=False)


def _render_report(assessment: _Assessment, result: CommandResult,
                   summary: str, root: Path) -> str:
    """生成自动写盘的 CPD 报告文本。

    Args:
        assessment (_Assessment): 判定中间结果。
        result (CommandResult): 命令结果。
        summary (str): 一行摘要（同时是 CheckResult.summary）。
        root (Path): 项目根目录。

    Returns:
        str: 报告内容：头部摘要、按规模排序的重复组、原始输出附录。
    """
    groups = assessment.groups
    files = _group_files(groups, root)
    lines = ["# CPD", "", summary, "", "## 摘要", ""]
    lines.append("- 重复组: {0}".format(len(groups)))
    if groups:
        largest = groups[0]
        lines.append("- 最大重复: {0} tokens / {1} 行".format(
            largest.tokens, largest.lines))
    lines.append("- 涉及文件: {0}".format(len(files)))
    if files:
        lines.append("- 文件列表: {0}".format("、".join(files)))
    lines.append("- PMD 退出码: {0}".format(result.returncode))
    lines.append("- 输出解析: {0}".format(
        _PARSE_MODE_LABELS.get(assessment.parse_mode, assessment.parse_mode)))
    if assessment.recoverable_error:
        lines.append(
            "- WARNING: PMD 报告可恢复错误（退出码 5，PMD 7.3+ 部分文件未能"
            "分析），重复结果可能不完整；请检查 PMD 报告与源码编码")
    if assessment.analyzed_files is not None:
        lines.append("- PMD 分析文件数: {0}".format(assessment.analyzed_files))
    lines.append("")
    if groups:
        lines.append("## 重复组（按 tokens 降序、lines 降序）")
        lines.append("")
        for order, group in enumerate(groups, 1):
            lines.append("### {0}. {1} tokens / {2} 行".format(
                order, group.tokens, group.lines))
            lines.append("")
            if group.occurrences:
                for item in group.occurrences:
                    lines.append("- {0}:{1}".format(
                        _display_path(item.file, root), item.start_line))
            else:
                lines.append("- （未解析到出现位置）")
            lines.append("")
    else:
        lines.append("## 重复组")
        lines.append("")
        lines.append("（未解析到重复组）")
        lines.append("")
    lines.append("## 附录：原始 PMD 输出")
    lines.append("")
    lines.append(result.output or "（无输出）")
    lines.append("")
    return "\n".join(lines)


def pmd_major_version(pmd: str, timeout: int | None = None) -> int | None:
    """探测 PMD 主版本，供按版本构造兼容的命令行。

    PMD 7 的 CPD 接受 ``-l``/``-f`` 短选项与 ``--no-fail-on-violation``，
    PMD 6 只接受长选项 ``--language``/``--format``，没有
    ``--no-fail-on-violation``（发现重复时退出码为 4，审计侧已按"发现违规"
    处理）。探测顺序：

    1. ``pmd --version``：PMD 7 输出 ``PMD 7.29.0 (...)``；
    2. 失败时 ``pmd cpd --help``：PMD 6.55 的 POSIX 启动脚本要求第一个参数是
       应用名，``--version`` 会直接报错；帮助文本的用法行可以区分 6.x 与 7.x。

    探测本身失败（不认识的包装脚本/输出）时返回 None，调用方按 7.x 构造命令
    （保持原有行为）。

    Args:
        pmd (str): ``which("pmd")`` 找到的可执行文件路径。
        timeout (int | None): 探测命令的超时秒数。

    Returns:
        int | None: PMD 主版本；无法识别时为 None。
    """
    result = run_command([pmd, "--version"], timeout=timeout)
    match = _PMD_VERSION.search(result.output or "")
    if match:
        return int(match.group(1))
    result = run_command([pmd, "cpd", "--help"], timeout=timeout)
    text = result.output or ""
    if _PMD6_HELP.search(text):
        return 6
    if _PMD7_HELP.search(text):
        return 7
    return None


def _cpd_command(pmd: str, cfg: Config, dirs: list[str],
                 major: int | None) -> list[str]:
    """按 PMD 主版本构造 CPD 命令行。

    PMD 6 用长选项 ``--language``/``--format``，不传
    ``--no-fail-on-violation``，并用空格分隔的 ``--exclude <path>``（6.55 不
    接受 ``--exclude=<path>``）；PMD 7 保持短选项、``--no-fail-on-violation``
    与 ``--exclude=<path>``。``--minimum-tokens``/``-d``/``--ignore-*`` 两个
    大版本一致。

    Args:
        pmd (str): pmd 可执行文件路径。
        cfg (Config): 完整配置对象。
        dirs (list[str]): 参与分析的绝对目录（逗号拼接传给 ``-d``）。
        major (int | None): PMD 主版本；None 表示无法识别，按 7.x 处理。

    Returns:
        list[str]: 完整命令行。
    """
    legacy = major is not None and major < 7
    cmd = [pmd, "cpd"]
    if legacy:
        cmd += ["--language", cfg.cpd.language,
                "--minimum-tokens", str(cfg.cpd.min_tokens),
                "--format", "xml",
                "-d", ",".join(dirs)]
    else:
        cmd += ["-l", cfg.cpd.language,
                "--minimum-tokens", str(cfg.cpd.min_tokens),
                "--no-fail-on-violation",
                "-d", ",".join(dirs),
                "-f", "xml"]
    if cfg.cpd.ignore_identifiers:
        cmd.append("--ignore-identifiers")
    if cfg.cpd.ignore_literals:
        cmd.append("--ignore-literals")
    for exclude in ExcludeMatcher(
            cfg.project.root, cfg.cpd.excludes).expand():
        if legacy:
            cmd.extend(["--exclude", exclude])
        else:
            cmd.append("--exclude=" + exclude)
    return cmd


def run_cpd(cfg: Config) -> CheckResult:
    """调用 PMD CPD，解析重复组并写入结构化报告。

    优先用 ``-f xml``（PMD 6 用 ``--format xml``）的结构化输出解析重复组；
    XML 不可解析时回退到锚定文本解析。判定基于解析出的组数与 PMD 退出码：
    缺 pmd/java 时 SKIPPED；没有可分析文件、命令失败、输出无法识别或 PMD
    未分析任何文件时记"未判定"并失败；解析成功且组数为 0 才通过。

    按 ``pmd --version``/``pmd cpd --help`` 探测 PMD 主版本：6.x 用长选项且
    接受"发现违规"退出码 4，7.x 用短选项与 ``--no-fail-on-violation``。
    外部命令（含探测）都受 ``project.timeout_sec`` 约束。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；报告已写入 ``cfg.cpd.report``，结构化结果在
        ``details`` 的 JSON 里。
    """
    report = cfg.cpd.report
    # 先判定跳过：SKIPPED 不写报告，也就不该在报告路径上产生任何副作用。
    # 这里不能返回 ``skipped_result``——它会调用 error_result 把原因写进报告，
    # 如果 report 指向 CMakeLists.txt 之类的项目文件，会在检查"跳过"时把项目
    # 文件覆盖掉（NA-1 的残留绕过路径）。与预检"缺 pmd 时不校验 cpd 路径"
    # 的口径保持一致：跳过就是什么都不写。
    reason = unavailable_reason()
    if reason is not None:
        return CheckResult("cpd", report, False, reason,
                           skipped=True, skip_reason=reason)
    pmd = which("pmd")
    if pmd is None:
        # unavailable_reason 与这里之间 PATH 理论上可能变；按同一条预启动
        # 判定降级，不要让 None 混进命令行。
        return CheckResult("cpd", report, False, _MISSING_PMD,
                           skipped=True, skip_reason=_MISSING_PMD)
    # 运行期二次防御：报告路径必须仍在项目根内且不覆盖源码（与预检同一
    # 实现）。放在任何 ensure_dir/写文件之前，避免先创建越界目录。
    check_write_file(cfg.project.root, report, "cpd.report",
                     cfg.reports.dir)
    ensure_dir(report.parent)

    files = iter_sources(cfg.project.root, cfg.cpd.dirs, cfg.cpd.excludes)
    if not files:
        return error_result(
            report, "cpd", "CPD",
            "cpd.dirs 中没有可分析文件；检查 dirs 与 excludes")
    dirs = [str((cfg.project.root / d).resolve()) for d in cfg.cpd.dirs]
    timeout = cfg.project.timeout_sec
    major = pmd_major_version(pmd, timeout)
    cmd = _cpd_command(pmd, cfg, dirs, major)
    result = run_command(cmd, cwd=cfg.project.root, timeout=timeout)
    assessment = _assess(result)
    summary, duplicate = _summary_line(assessment, result, cfg.project.root)
    report.write_text(
        _render_report(assessment, result, summary, cfg.project.root),
        encoding="utf-8")
    return CheckResult(
        "cpd", report, duplicate is False, summary,
        details=_details_json(assessment, result, duplicate, cfg.project.root))
