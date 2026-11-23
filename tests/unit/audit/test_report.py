# -*- coding: utf-8 -*-
"""``cxx_tools.audit.report`` 的单元测试。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.report import (error_result, merge_sections, skipped_result,
                              write_summary, write_text_summary)
from cxx_tools.audit.types import CheckResult


def _entry(name, ok=True, skipped=False):
    """构造检查结果。"""
    return CheckResult(name, Path("/tmp/{0}.txt".format(name)), ok, "summary",
                       skipped=skipped)


class TestReport(unittest.TestCase):
    """汇总文件与结果工厂。"""

    def test_write_summary_creates_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp) / "reports" / "nested"
            path = write_summary(reports, [_entry("compat")])
            self.assertTrue(path.is_file())

    def test_write_summary_all_passed_sets_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_summary(Path(tmp), [_entry("compat")])
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(data["ok"])
        self.assertFalse(data["skipped_all"])

    def test_write_summary_failure_marks_not_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_summary(Path(tmp), [_entry("compat", ok=False)])
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(data["ok"])
        self.assertFalse(data["skipped_all"])

    def test_write_summary_all_skipped_marks_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_summary(Path(tmp), [_entry("cpd", skipped=True)])
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(data["ok"])
        self.assertTrue(data["skipped_all"])
        self.assertIn("reason", data)

    def test_write_text_summary_lists_check_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_text_summary(Path(tmp), [_entry("compat")])
            text = path.read_text(encoding="utf-8")
        self.assertIn("compat", text)

    def test_error_result_returns_failure_and_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "reports" / "compat.txt"
            result = error_result(report, "compat", "Compat", "boom")
            self.assertFalse(result.ok)
            self.assertTrue(report.is_file())

    def test_error_result_truncates_long_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "reports" / "compat.txt"
            result = error_result(report, "compat", "Compat", "x" * 500)
        self.assertLessEqual(len(result.summary), 180)
        self.assertGreater(len(result.summary), 0)

    def test_skipped_result_sets_skip_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "reports" / "cpd.txt"
            result = skipped_result(report, "cpd", "CPD", "missing pmd")
        self.assertTrue(result.skipped)
        self.assertFalse(result.ok)
        self.assertEqual(result.skip_reason, "missing pmd")

    def test_merge_sections_combines_sections(self):
        text = merge_sections("ASan", ["## a", "## b"])
        self.assertTrue(text.startswith("# ASan"))
        self.assertIn("## a", text)
        self.assertIn("## b", text)


if __name__ == "__main__":
    unittest.main()
