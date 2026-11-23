# -*- coding: utf-8 -*-
"""``cxx_tools.audit.rules`` 的单元测试。"""

import sys
from pathlib import Path
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.rules import (ASAN_CHECKS, COMPAT_RULES, DEFAULT_TIDY_GROUPS,
                             TIDY_GROUPS, UBSAN_CHECKS, VALGRIND_CHECKS)


class TestRules(unittest.TestCase):
    """规则名单是配置校验与检查实现的单一来源。"""

    def test_compat_rules_expose_documented_names(self):
        expected = {"enum_class", "nested_class", "lambda", "rvalue_ref",
                    "move", "variadic_template", "std_concurrency", "cxx11"}
        self.assertEqual(set(COMPAT_RULES), expected)

    def test_compat_rules_have_non_empty_descriptions(self):
        for name, text in COMPAT_RULES.items():
            self.assertTrue(text.strip(), name)

    def test_asan_checks_expose_supported_names(self):
        self.assertEqual(ASAN_CHECKS,
                         frozenset({"detect_leaks",
                                    "detect_stack_use_after_return"}))

    def test_tidy_groups_expose_supported_names_and_checks(self):
        expected = {
            "null_pointer", "uninitialized", "memory", "lifetime",
            "integer", "common_bugs", "bounds_ub", "performance",
            "compiler_warnings", "modernize", "style",
        }
        self.assertEqual(set(TIDY_GROUPS), expected)
        for name, checks in TIDY_GROUPS.items():
            self.assertTrue(checks, name)
            self.assertTrue(all(item.strip() for item in checks), name)
        self.assertIn(DEFAULT_TIDY_GROUPS[0], TIDY_GROUPS)

    def test_ubsan_checks_expose_supported_names(self):
        self.assertIn("undefined", UBSAN_CHECKS)
        self.assertIn("integer", UBSAN_CHECKS)
        self.assertEqual(len(UBSAN_CHECKS), 5)

    def test_valgrind_checks_expose_supported_names(self):
        self.assertEqual(VALGRIND_CHECKS,
                         frozenset({"leaks", "uninitialized"}))


if __name__ == "__main__":
    unittest.main()
