# -*- coding: utf-8 -*-
"""``cxx_tools.audit.report`` 的单元测试。"""

import json
import tempfile
import unittest
from pathlib import Path


from cxx_tools.audit.report import (error_result, invalidate_summary,
                              skipped_result, summary_paths,
                              write_summary, write_text_summary)
from cxx_tools.audit.types import CheckResult, result_label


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

    def test_built_entry_is_labeled_and_not_failure(self):
        entry = CheckResult("asan", Path("/tmp/asan"), True, "built",
                            built=True)
        self.assertEqual(result_label(entry), "BUILT")
        with tempfile.TemporaryDirectory() as tmp:
            path = write_text_summary(Path(tmp), [entry])
            text = path.read_text(encoding="utf-8")
        self.assertIn("[BUILT] asan", text)

    def test_write_summary_marks_built_entry_executed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_summary(
                Path(tmp),
                [CheckResult("asan", Path("/tmp/asan"), True, "built",
                             built=True)])
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(data["ok"])
        self.assertFalse(data["skipped_all"])
        self.assertTrue(data["checks"][0]["built"])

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


class TestInvalidateSummary(unittest.TestCase):
    """单项运行前失效旧 summary（bug-hunt NA-4）。"""

    def test_summary_paths_are_fixed_names_under_reports_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp) / "reports"
            self.assertEqual(summary_paths(reports),
                             (reports / "summary.json",
                              reports / "summary.txt"))

    def test_invalidate_removes_both_summary_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp) / "reports"
            json_path, txt_path = summary_paths(reports)
            write_summary(reports, [_entry("compat")])
            write_text_summary(reports, [_entry("compat")])
            removed = invalidate_summary(reports)
            self.assertEqual(sorted(removed), sorted([json_path, txt_path]))
            self.assertFalse(json_path.exists())
            self.assertFalse(txt_path.exists())

    def test_invalidate_missing_files_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp) / "reports"
            self.assertEqual(invalidate_summary(reports), [])
            self.assertFalse(reports.exists())

    def test_invalidate_keeps_check_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp) / "reports"
            write_summary(reports, [_entry("compat")])
            check_report = reports / "compat.txt"
            check_report.write_text("report\n", encoding="utf-8")
            invalidate_summary(reports)
            self.assertTrue(check_report.is_file())


if __name__ == "__main__":
    unittest.main()
