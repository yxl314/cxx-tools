# -*- coding: utf-8 -*-
"""``cxx_tools.audit.registry`` 的单元测试。"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock


from cxx_tools.audit.registry import CHECKS, find, select_checks
from tests.support.audit.project import load_config_text, prepare_project

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[asan]
[debug]
"""


class TestRegistry(unittest.TestCase):
    """检查器注册表元数据与查询。"""

    def test_checks_expose_unique_names(self):
        names = [spec.name for spec in CHECKS]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(name for name in names))

    def test_every_check_run_is_callable(self):
        for spec in CHECKS:
            self.assertTrue(callable(spec.run), spec.name)

    def test_every_check_exposes_describe_callable(self):
        for spec in CHECKS:
            self.assertTrue(callable(spec.describe), spec.name)

    def test_select_checks_none_and_all_return_every_check(self):
        self.assertEqual([spec.name for spec in select_checks(None)],
                         [spec.name for spec in CHECKS])
        self.assertEqual([spec.name for spec in select_checks([])],
                         [spec.name for spec in CHECKS])
        self.assertEqual([spec.name for spec in select_checks(["all"])],
                         [spec.name for spec in CHECKS])

    def test_select_checks_keeps_registry_order_and_deduplicates(self):
        names = ["cpd", "compat", "cpd"]
        self.assertEqual([spec.name for spec in select_checks(names)],
                         ["compat", "cpd"])

    def test_tidy_describe_includes_checks_and_header_filter(self):
        # dry-run 摘要与报告共用同一份 checks/header filter 生成逻辑。
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), BASE)
            detail = find("tidy").describe(cfg)
        self.assertIn("checks=-*,bugprone-*", detail)
        self.assertIn("header_filter=", detail)
        self.assertIn("src", detail)
        self.assertIn("db_stale_policy=warn", detail)

    def test_find_known_name_returns_spec(self):
        self.assertEqual(find("tidy").name, "tidy")

    def test_find_unknown_name_raises_key_error(self):
        with self.assertRaises(KeyError):
            find("no-such-check")

    def test_cpd_tools_declare_pmd_optional(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), BASE)
            tools = find("cpd").tools(cfg)
        self.assertEqual([tool.name for tool in tools], ["pmd"])
        self.assertFalse(tools[0].required)

    def test_asan_unsupported_is_none_on_posix(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=False):
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), BASE)
            self.assertIsNone(find("asan").unsupported(cfg))

    def test_asan_unsupported_reason_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), BASE)
            self.assertIsNotNone(find("asan").unsupported(cfg))


if __name__ == "__main__":
    unittest.main()
