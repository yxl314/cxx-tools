# -*- coding: utf-8 -*-
"""PMD CPD 重复代码检查。"""

from __future__ import annotations

import os
from shutil import which

from ...common import host
from ...common.pathmatch import ExcludeMatcher
from ..config.model import Config
from ...common.paths import ensure_dir
from ...common.process import run_command
from ..report import error_result, skipped_result
from ..sources import iter_sources
from ..types import CheckResult

_MISSING_PMD = ("未找到 pmd；CPD 需要 PMD（依赖 Java）。安装 pmd-bin 后把 pmd 加入 PATH；"
                "Windows 上还需要把 java 加入 PATH")

_MISSING_JAVA = ("已找到 pmd，但未找到 java：pmd 的启动脚本要求 java 在 PATH 中。"
                 "请安装 JRE 并把 java 加入 PATH")

_MISSING_MESSAGES = {"pmd": _MISSING_PMD, "java": _MISSING_JAVA}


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


def unavailable_reason(cfg: Config) -> str | None:
    """返回"本机现在跑不了 CPD"的明确原因；可以跑时返回 None。

    与构建型检查不同，CPD 本身跨平台可用：缺的只是外部依赖（pmd、
    java）。这里把缺件收成一份原因，运行期据此返回 SKIPPED；预检的可选
    工具提示读 :func:`missing_tool`，与这里同一套判断。

    Args:
        cfg (Config): 完整配置对象（当前判定与配置内容无关）。

    Returns:
        str | None: 缺件时返回原因，否则返回 None。
    """
    return _MISSING_MESSAGES.get(missing_tool())


def run_cpd(cfg: Config) -> CheckResult:
    """调用 PMD CPD 并写入重复度报告。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；缺 pmd/java 时标记为 skipped，没有可分析文件
        或发现重复代码时失败。工具一旦真的启动，任何非零退出都按失败记账，
        不再根据输出文本猜测"是不是环境缺件"（那会把真失败洗成 SKIPPED）。
    """
    report = cfg.cpd.report
    ensure_dir(report.parent)
    reason = unavailable_reason(cfg)
    if reason is not None:
        return skipped_result(report, "cpd", "CPD", reason)
    pmd = which("pmd")
    if pmd is None:
        # unavailable_reason 与这里之间 PATH 理论上可能变；按同一条预启动
        # 判定降级，不要让 None 混进命令行。
        return skipped_result(report, "cpd", "CPD", _MISSING_PMD)

    files = iter_sources(cfg.project.root, cfg.cpd.dirs, cfg.cpd.excludes)
    if not files:
        return error_result(
            report, "cpd", "CPD",
            "cpd.dirs 中没有可分析文件；检查 dirs 与 excludes")
    dirs = [str((cfg.project.root / d).resolve()) for d in cfg.cpd.dirs]
    cmd = [pmd, "cpd", "-l", cfg.cpd.language,
           "--minimum-tokens", str(cfg.cpd.min_tokens),
           "--no-fail-on-violation",
           "-d", ",".join(dirs),
           "-f", "text"]
    if cfg.cpd.ignore_identifiers:
        cmd.append("--ignore-identifiers")
    if cfg.cpd.ignore_literals:
        cmd.append("--ignore-literals")
    for exclude in ExcludeMatcher(
            cfg.project.root, cfg.cpd.excludes).expand():
        cmd.append("--exclude=" + exclude)
    result = run_command(cmd, cwd=cfg.project.root)
    text = result.output or "（无输出）"
    report.write_text("# CPD\n\n" + text + "\n", encoding="utf-8")
    has_dup = "Found a" in text
    no_input = "No files to analyze" in text
    if not result.ok:
        # 命令没跑完时不能写“重复=否”：那会把“没有分析”说成“没有重复”。
        duplicate = "未判定（命令失败）"
    elif no_input:
        duplicate = "未判定（无可用输入文件）"
    else:
        duplicate = "是" if has_dup else "否"
    return CheckResult(
        "cpd", report, result.ok and not has_dup and not no_input,
        "退出码={0}，重复={1}{2}".format(
            result.returncode, duplicate,
            "，无可用输入文件" if no_input else ""))
