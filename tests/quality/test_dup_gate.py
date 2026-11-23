# -*- coding: utf-8 -*-
"""``tools/quality.py dup`` 的单元测试：策略、allowlist 与 BLOCKED 语义。"""

from pathlib import Path
import sys
import unittest
from unittest import mock


from tests.support.quality_gate import REPO_ROOT, load_tool
from tests.support.requirements import needs_tool

quality = load_tool("quality")


def _cpd(tokens, cross_pairs=()):
    """构造 CPD 指标（只含策略用到的字段）。"""
    return {
        "src_min80": {"tokens": tokens["src"], "blocks": 0},
        "src_cross_min30": {
            "tokens": sum(pair[1] for pair in cross_pairs),
            "blocks": len(cross_pairs),
            "pairs": [{"modules": modules, "blocks": 1, "tokens": value}
                      for modules, value in cross_pairs],
        },
        "tests_min50": {"tokens": tokens.get("tests50", tokens["tests"]),
                        "blocks": 0},
        "tests_min80": {"tokens": tokens["tests"], "blocks": 0},
    }


def _semantic(groups=()):
    """构造语义指标。"""
    return {
        "cross_callables": [
            {"modules": ["a", "b"], "count": 2,
             "entries": [{"file": entry[0], "name": entry[1], "line": 1}
                         for entry in group]}
            for group in groups
        ],
        "callables": [],
        "file_pairs": [],
        "files": [],
    }


class TestDupPolicy(unittest.TestCase):
    """阈值判断、allowlist 额度与未登记重复。"""

    def evaluate(self, cpd, semantic):
        """用给定指标评估门禁。"""
        with mock.patch.object(quality, "cpd_metrics", return_value=cpd), \
                mock.patch.object(quality, "semantic_metrics",
                                  return_value=semantic):
            return quality.evaluate_dup(REPO_ROOT)

    def checks(self, report):
        """返回 name -> check 的映射。"""
        return {check["name"]: check for check in report["checks"]}

    def test_baseline_passes(self):
        """当前仓库的测得值应全部通过。"""
        report = self.evaluate(
            _cpd({"src": 81, "tests": 900, "tests50": 5000},
                 [("audit + common", 36), ("ci + standardize", 31)]),
            _semantic())
        self.assertTrue(all(check["ok"] for check in report["checks"]))

    def test_src_tokens_over_limit_fails(self):
        """src min=80 超过 120 token 失败。"""
        report = self.evaluate(_cpd({"src": 121, "tests": 0}), _semantic())
        self.assertFalse(self.checks(report)["src_min80_tokens"]["ok"])

    def test_unregistered_cross_module_fails(self):
        """未登记的跨模块重复计入违规 token。"""
        report = self.evaluate(
            _cpd({"src": 0, "tests": 0}, [("audit + pkg", 50)]),
            _semantic())
        check = self.checks(report)["src_cross_min30"]
        self.assertFalse(check["ok"])
        self.assertEqual(50, check["observed"])

    def test_allowlisted_cross_module_passes(self):
        """已登记且在上限内的跨模块重复通过。"""
        report = self.evaluate(
            _cpd({"src": 0, "tests": 0}, [("audit + common", 36)]),
            _semantic())
        self.assertTrue(self.checks(report)["src_cross_min30"]["ok"])

    def test_allowlisted_cross_module_over_budget_fails(self):
        """已登记但超过额度的跨模块重复失败。"""
        report = self.evaluate(
            _cpd({"src": 0, "tests": 0}, [("audit + common", 46)]),
            _semantic())
        self.assertFalse(self.checks(report)["src_cross_min30"]["ok"])

    def test_tests_tokens_over_limit_fails(self):
        """tests min=80 超过阈值失败。"""
        report = self.evaluate(_cpd({"src": 0, "tests": 1201}), _semantic())
        self.assertFalse(self.checks(report)["tests_min80_tokens"]["ok"])

    def test_tests_min50_over_limit_fails(self):
        """tests min=50 超过 6,000 token 失败。"""
        report = self.evaluate(
            _cpd({"src": 0, "tests": 0, "tests50": 6201}), _semantic())
        self.assertFalse(self.checks(report)["tests_min50_tokens"]["ok"])

    def test_unregistered_callable_group_fails(self):
        """未登记的跨模块同构可调用体失败。"""
        report = self.evaluate(
            _cpd({"src": 0, "tests": 0}), _semantic([
                (("src/cxx_tools/ci/x.py", "foo"),
                 ("src/cxx_tools/audit/y.py", "bar")),
            ]))
        self.assertFalse(self.checks(report)["src_cross_callables"]["ok"])

    def test_allowlisted_callable_group_passes(self):
        """allowlist 登记的入口薄壳组通过。"""
        report = self.evaluate(
            _cpd({"src": 0, "tests": 0}), _semantic([
                (("src/cxx_tools/ci/__init__.py", "main"),
                 ("src/cxx_tools/standardize/__init__.py", "main")),
            ]))
        self.assertTrue(self.checks(report)["src_cross_callables"]["ok"])

    def test_cli_dup_returns_blocked_when_pmd_missing(self):
        """pmd 缺失时 dup 以 3（BLOCKED）退出，不算通过。"""
        unavailable = quality._load_tool("dup_report").ToolUnavailable(
            "pmd 不在 PATH")
        with mock.patch.object(quality, "cpd_metrics",
                               side_effect=unavailable):
            self.assertEqual(3, quality.main(["dup"]))

    @needs_tool("pmd")
    def test_repository_dup_gate_passes(self):
        """仓库自身的重复度门禁通过（需要 pmd）。"""
        self.assertEqual(0, quality.main(["dup"]))


if __name__ == "__main__":
    unittest.main()
