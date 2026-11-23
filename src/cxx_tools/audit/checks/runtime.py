# -*- coding: utf-8 -*-
"""运行型检查（ASan / UBSan / Valgrind）的共同骨架。

三者的流程同构：平台策略跳过 → 解析 targets →（可选）前置检查 → 单 target
直接跑 / 多 target 分节汇总 → 写报告 → ``CheckResult``。差异只在"怎么构建、
怎么准备命令、怎么判红、单 target 报告与摘要怎么写"，这些由子类钩子提供；
骨架本身只写一份，预检、CLI 与报告字段因此不会在三个检查间漂移。
"""

from __future__ import annotations

from ..build import target_names
from ..errors import BuildError
from ..report import error_result, merge_sections, skipped_result
from ..types import CheckResult
from .lifecycle import collect_target_sections
from ...common.paths import ensure_dir


class RuntimeCheck:
    """运行型检查的骨架。子类实现领域钩子。

    Attributes:
        key (str): 检查名，例如 ``asan``。
        title (str): 报告标题，例如 ``ASan``。
        label (str): 错误/跳过文案里的名字，例如 ``ASan``。
        empty_section_text (str): 多 target 报告里没有日志时的占位文本。
    """

    key = ""
    title = ""
    label = ""
    empty_section_text = "（无报告）"

    # ---- 领域钩子 -------------------------------------------------------
    def section(self, cfg):
        """返回该检查的配置段对象（配置段名与 ``key`` 相同）。"""
        return getattr(cfg, self.key)

    def report_path(self, cfg):
        """返回该检查的报告路径。"""
        return self.section(cfg).report

    def unavailable_reason(self, cfg):
        """返回平台策略跳过的原因；可用时返回 None。"""
        return None

    def precheck(self, cfg):
        """运行前的前置检查。

        Returns:
            CheckResult | None: 返回结果表示提前结束（例如缺工具 → skipped）。
        """
        return None

    def run_target(self, cfg, target_name, report, use_hooks):
        """构建并运行一个 target。

        Returns:
            tuple: ``(CommandResult, target, details, bad)``。
        """
        raise NotImplementedError

    def single_result(self, cfg, report, target, result, details, bad):
        """单 target 的结果（报告与摘要由各检查决定）。"""
        raise NotImplementedError

    def multi_summary(self, cfg, targets, failed, text):
        """多 target 的摘要行。"""
        return "目标数={0}，失败={1}".format(len(targets), len(failed))

    # ---- 骨架 -----------------------------------------------------------
    def run(self, cfg):
        """执行检查。

        Args:
            cfg (Config): 完整配置对象。

        Returns:
            CheckResult: 检查结果。
        """
        report = self.report_path(cfg)
        reason = self.unavailable_reason(cfg)
        if reason is not None:
            # 平台不支持要先于目标/构建判断：不应该先报"没有配置 target"，
            # 更不应该白跑一次构建。
            return skipped_result(report, self.key, self.label, reason)
        try:
            targets = target_names(cfg, self.section(cfg))
        except BuildError as exc:
            return error_result(report, self.key, self.label, str(exc))

        early = self.precheck(cfg)
        if early is not None:
            return early

        if len(targets) == 1:
            try:
                result, target, details, bad = self.run_target(
                    cfg, targets[0], report, True)
            except BuildError as exc:
                return error_result(report, self.key, self.label, str(exc))
            return self.single_result(
                cfg, report, target, result, details, bad)

        def runner(target_name, target_report):
            """运行一个 target；失败信息由分节汇总。"""
            return self.run_target(cfg, target_name, target_report, False)

        sections, failed = collect_target_sections(
            targets, report, runner, self.empty_section_text)
        text = merge_sections(self.title, sections)
        ensure_dir(report.parent)
        report.write_text(text, encoding="utf-8")
        return CheckResult(self.key, report, not failed,
                           self.multi_summary(cfg, targets, failed, text))
