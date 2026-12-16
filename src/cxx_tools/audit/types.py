# -*- coding: utf-8 -*-
"""领域类型：检查结果与它的判定规则。

这里只有数据和纯函数，不碰文件系统、不碰 subprocess——所以它可以被任何
模块 import 而不引入副作用。
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class CheckResult:
    """单个检查项的执行结果。

    Attributes:
        name (str): 检查项名称。
        report (Path): 报告文件路径；构建类检查不写报告文件，这里是构建产物
            或构建目录路径。
        ok (bool): 是否通过。
        summary (str): 一行摘要。
        details (str): 额外详情。
        skipped (bool): 本机/本平台跑不了这一项（缺工具、平台不支持或未配置
            测试等），这次运行没跑成。
        built (bool): 只构建、未运行；此时 ok=True 但不算“检查通过”。
        build_error (bool): 构建失败（退出码与配置/构建错误一致，为 2）。
        skip_reason (str): 被跳过时的完整原因（供 summary 与"全跳过"汇总使用）；
            未跳过时为空串。

    skipped 与 ok=False 是两件事：前者是环境/平台/配置不适用（没装 pmd 等
    可选工具、平台不支持、未配置测试），后者是代码真有问题。把缺件判成失败，
    会让"机器上少装一个可选工具"变成"这个项目不合格"——门禁从此在那种机器上
    永远红，而问题并不在代码里。
    """

    name: str
    report: Path
    ok: bool
    summary: str
    details: str = ""
    skipped: bool = False
    built: bool = False
    build_error: bool = False
    skip_reason: str = ""


def result_label(entry: CheckResult) -> str:
    """返回一项的档位。

    SKIPPED 是"本机/本平台跑不了这一项（缺工具、平台不支持、未配置测试），
    这次运行没跑成"，与"代码有问题"是两回事。混成一档时，少装一个可选工具
    会让整个项目的门禁永远红，而问题并不在代码里。

    Args:
        entry (CheckResult): 检查结果。

    Returns:
        str: ``OK``、``BUILT``、``SKIPPED`` 或 ``FAIL``。
    """
    if entry.skipped:
        return "SKIPPED"
    if entry.built:
        return "BUILT"
    return "OK" if entry.ok else "FAIL"


def is_failure(entry: CheckResult) -> bool:
    """判断这一项是否该让整轮失败。跳过的项不算。

    Args:
        entry (CheckResult): 检查结果。

    Returns:
        bool: 失败且未被标记为跳过时返回 True。
    """
    return not entry.ok and not entry.skipped
