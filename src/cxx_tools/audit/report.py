# -*- coding: utf-8 -*-
"""检查结果汇总输出与检查结果工厂。

检查项自己的报告格式由各检查模块负责；这里提供的是所有检查共用的部分：
summary 文件、失败/跳过结果，以及多 target 报告的分节合并。
"""

from __future__ import annotations

from dataclasses import asdict, replace
from pathlib import Path
import json

from .types import CheckResult, is_failure, result_label
from ..common.paths import ensure_dir

__all__ = [
    "error_result",
    "merge_sections",
    "skipped_result",
    "write_summary",
    "write_text_summary",
]

# 摘要一行最多多少字符。报告要能一屏看完，但也不该被一条超长错误撑爆。
SUMMARY_LIMIT = 160
SUMMARY_KEEP = 157          # 留三个字符给 "..."


def write_summary(reports_dir: Path, entries: list[CheckResult]) -> Path:
    """写入 summary.json。

    没有任何检查真正执行（全部 SKIPPED）时 ``ok`` 为 false 并标
    ``skipped_all``：没有执行任何检查就不算通过，与 ``all`` 的退出码 2 一致。
    每项的结构化跳过原因在 ``checks[].skip_reason`` 里。

    Args:
        reports_dir (Path): 报告目录。
        entries (list[CheckResult]): 各检查项结果。

    Returns:
        Path: summary.json 路径。
    """
    ensure_dir(reports_dir)
    executed = [entry for entry in entries if not entry.skipped]
    data = {
        "ok": bool(executed) and all(not is_failure(e) for e in entries),
        "skipped_all": not executed,
        # dict 合并用 dict(mapping, **kwargs) 而不是 3.9+ 的 ``|``，保持
        # Python 3.8 可运行。
        "checks": [dict(asdict(e), report=str(e.report)) for e in entries],
    }
    if not executed:
        data["reason"] = "all enabled checks skipped"
    path = reports_dir / "summary.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_text_summary(reports_dir: Path, entries: list[CheckResult]) -> Path:
    """写入 summary.txt。

    Args:
        reports_dir (Path): 报告目录。
        entries (list[CheckResult]): 各检查项结果。

    Returns:
        Path: summary.txt 路径。
    """
    ensure_dir(reports_dir)
    executed = [entry for entry in entries if not entry.skipped]
    path = reports_dir / "summary.txt"
    with path.open("w", encoding="utf-8") as fh:
        fh.write("cxx-audit summary\n")
        fh.write("================\n")
        if not executed:
            fh.write("WARNING: no check was executed; all enabled checks were skipped\n")
        for e in entries:
            fh.write(f"[{result_label(e)}] {e.name}: {e.summary}\n")
            fh.write(f"       {e.report}\n")
    return path


def error_result(path: Path, name: str, title: str, message: str) -> CheckResult:
    """写一个错误报告并返回失败结果。

    检查项在开工前就失败时（缺配置、构建失败、目标未配置）用它：报告里既有
    人能读的原因，返回值也带着一行摘要。

    Args:
        path (Path): 报告文件路径。
        name (str): 检查项名称，与注册表一致。
        title (str): 报告标题，用于人工阅读。
        message (str): 错误信息。

    Returns:
        CheckResult: ``ok=False`` 的结果。
    """
    ensure_dir(path.parent)
    path.write_text(f"# {title}\n\n{message}\n", encoding="utf-8")
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    summary = lines[0] if lines else title
    if len(summary) > SUMMARY_LIMIT:
        summary = summary[:SUMMARY_KEEP] + "..."
    return CheckResult(
        name=name, report=path, ok=False, summary=summary + "（详见报告）",
        details=message)


def skipped_result(path: Path, name: str, title: str,
                   message: str) -> CheckResult:
    """机器上缺工具：写报告、标 skipped，不判红。

    Args:
        path (Path): 报告文件路径。
        name (str): 检查项名称，与注册表一致。
        title (str): 报告标题，用于人工阅读。
        message (str): 跳过原因。

    Returns:
        CheckResult: ``skipped=True`` 的结果；``skip_reason`` 带完整原因。
    """
    return replace(error_result(path, name, title, message), skipped=True,
                   skip_reason=message)


def merge_sections(title: str, sections: list[str]) -> str:
    """把多 target 的分节合并成一份报告。

    Args:
        title (str): 报告标题。
        sections (list[str]): 每个 target 一节。

    Returns:
        str: 完整报告文本。
    """
    return "# {0}\n\n{1}\n".format(title, "\n".join(sections))
