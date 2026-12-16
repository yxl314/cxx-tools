# -*- coding: utf-8 -*-
"""检查结果汇总输出与检查结果工厂。

检查项自己的报告格式由各检查模块负责；这里提供的是所有检查共用的部分：
summary 文件、失败/跳过结果。
"""

from dataclasses import asdict, replace
from pathlib import Path
import json

from .types import CheckResult, is_failure, result_label
from ..common.paths import ensure_dir
from ..common.text import truncate

__all__ = [
    "error_result",
    "invalidate_summary",
    "skipped_result",
    "summary_paths",
    "write_summary",
    "write_text_summary",
]

# 摘要一行最多多少字符。报告要能一屏看完，但也不该被一条超长错误撑爆；
# 省略号占位由 :func:`cxx_tools.common.text.truncate` 统一计算。
SUMMARY_LIMIT = 160


def write_summary(reports_dir: Path, entries: list[CheckResult]) -> Path:
    """写入 summary.json。

    没有任何检查真正执行（全部 SKIPPED）时 ``ok`` 为 false 并标
    ``skipped_all``：没有执行任何检查就不算通过，与 ``all``/组合检查的
    退出码 2 一致。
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
        "checks": [{**asdict(e), "report": str(e.report)} for e in entries],
    }
    if not executed:
        data["reason"] = "all requested checks were skipped"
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
            fh.write("WARNING: no check was executed; all requested checks were skipped\n")
        for e in entries:
            fh.write(f"[{result_label(e)}] {e.name}: {e.summary}\n")
            fh.write(f"       {e.report}\n")
    return path


def summary_paths(reports_dir: Path) -> tuple[Path, Path]:
    """返回 summary 文件路径 (summary.json, summary.txt)。

    Args:
        reports_dir (Path): 报告目录。

    Returns:
        tuple[Path, Path]: 两个 summary 文件路径。
    """
    return reports_dir / "summary.json", reports_dir / "summary.txt"


def invalidate_summary(reports_dir: Path) -> list[Path]:
    """删除上一次运行留下的 summary 文件，返回实际删除的路径。

    单项检查不写 summary：如果沿用上一次 ``all``/多检查组合留下的
    ``summary.json``，CI 会把旧判定当成最新结论（重新跑单项通过后仍读到
    旧失败，或反之）。因此单项运行开始前主动失效旧 summary——宁可没有
    summary，也不留下误导性的旧文件。

    Args:
        reports_dir (Path): 报告目录。

    Returns:
        list[Path]: 实际删除的文件；原本不存在时为空列表。
    """
    removed: list[Path] = []
    for path in summary_paths(reports_dir):
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        removed.append(path)
    return removed


def error_result(path: Path, name: str, title: str, message: str) -> CheckResult:
    """写一个错误报告并返回失败结果。

    检查项在开工前就失败时（缺配置、构建失败、没有可检查的文件）用它：报告里既有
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
    summary = truncate(summary, SUMMARY_LIMIT)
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
