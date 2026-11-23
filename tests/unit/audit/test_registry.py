# -*- coding: utf-8 -*-
"""``cxx_tools.audit.registry`` 的单元测试。"""

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.registry import CHECKS, enabled_checks, find
from tests.support.audit.project import load_config_text, prepare_project

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = false
[compat]
enabled = true
[cpd]
enabled = true
[asan]
enabled = false
[valgrind]
enabled = false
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

    def test_enabled_checks_follows_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), BASE)
            names = [spec.name for spec in enabled_checks(cfg)]
            self.assertEqual(names, ["compat", "cpd", "ubsan"])
            disabled = dataclasses.replace(
                cfg, compat=dataclasses.replace(cfg.compat, enabled=False))
            self.assertEqual([spec.name for spec in enabled_checks(disabled)],
                             ["cpd", "ubsan"])

    def test_tidy_describe_includes_checks_and_header_filter(self):
        # dry-run 摘要与报告共用同一份 checks/header filter 生成逻辑。
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            cfg = load_config_text(
                Path(tmp), BASE.replace("[tidy]\nenabled = false",
                                        "[tidy]\nenabled = true"))
            detail = find("tidy").describe(cfg)
        self.assertIn("checks=-*,bugprone-*", detail)
        self.assertIn("header_filter=", detail)
        self.assertIn("src", detail)
        self.assertIn("db_stale_policy=warn", detail)

    def test_ubsan_is_enabled_by_default_and_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), BASE)
            self.assertIn("ubsan", [spec.name for spec in enabled_checks(cfg)])
            cfg = load_config_text(Path(tmp), BASE + "[ubsan]\nenabled = false\n")
            self.assertNotIn("ubsan", [spec.name for spec in enabled_checks(cfg)])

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
