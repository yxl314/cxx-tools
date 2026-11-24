# -*- coding: utf-8 -*-
"""standardize/staging 的单元测试。"""

from pathlib import Path
import json
import os
import sys
import tempfile
import unittest


from cxx_tools.standardize import staging
from cxx_tools.standardize.errors import StandardizeError


class TestStaging(unittest.TestCase):
    """暂存、冲突校验与 apply 的公开行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "a.cpp"
        self.source.write_bytes(b"int a;\n")
        self.cfg = {"root": str(self.root),
                    "stage_dir": str(self.root / ".standardize")}

    def tearDown(self):
        self._tmp.cleanup()

    def _stage(self, result=b"int  a;\n", original=b"int a;\n"):
        mode = os.stat(str(self.source)).st_mode
        entry = staging.save_result(
            self.cfg, "a.cpp", result, staging.sha256_hex(original), mode)
        staging.write_meta(self.cfg, [entry], [])

    def test_apply_stage_writes_result_back(self):
        self._stage()
        self.assertEqual(staging.apply_stage(self.cfg), 1)
        self.assertEqual(self.source.read_text(encoding="utf-8"), "int  a;\n")

    def test_apply_stage_conflict_raises(self):
        self._stage()
        self.source.write_text("int b;\n", encoding="utf-8")
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)

    def test_apply_stage_missing_meta_raises(self):
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)

    def test_apply_stage_tampered_file_raises(self):
        self._stage()
        staged = os.path.join(self.cfg["stage_dir"], "stage", "a.cpp")
        with open(staged, "wb") as stream:
            stream.write(b"tampered\n")
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)

    def test_sha256_hex_is_stable(self):
        self.assertEqual(staging.sha256_hex(b"int a;\n"),
                         staging.sha256_hex(b"int a;\n"))
        self.assertNotEqual(staging.sha256_hex(b"a"), staging.sha256_hex(b"b"))

    def test_clear_stage_removes_existing_directory(self):
        staging.write_meta(self.cfg, [])
        self.assertTrue(os.path.isdir(self.cfg["stage_dir"]))
        staging.clear_stage(self.cfg)
        self.assertFalse(os.path.isdir(self.cfg["stage_dir"]))

    def test_clear_stage_rejects_outside_root(self):
        cfg = {"root": str(self.root),
               "stage_dir": str(self.root.parent / "outside-stage")}
        with self.assertRaises(StandardizeError):
            staging.clear_stage(cfg)

    def test_clear_stage_reports_removal_failure(self):
        from unittest import mock
        staging.write_meta(self.cfg, [])
        with mock.patch("shutil.rmtree", side_effect=OSError("denied")):
            with self.assertRaises(StandardizeError):
                staging.clear_stage(self.cfg)

    def test_save_result_recovers_when_parent_appeared(self):
        from unittest import mock
        cfg = {"root": str(self.root),
               "stage_dir": str(self.root / ".standardize")}
        parent = os.path.join(cfg["stage_dir"], "stage")
        def fake_makedirs(path, *args, **kwargs):
            missing = []
            current = path
            while current and not os.path.isdir(current):
                missing.append(current)
                parent = os.path.dirname(current)
                if parent == current:
                    break
                current = parent
            for item in reversed(missing):
                os.mkdir(item)
            raise OSError("raced")

        with mock.patch("os.makedirs", side_effect=fake_makedirs):
            entry = staging.save_result(cfg, "a.cpp", b"x",
                                        staging.sha256_hex(b"y"), 0o644)
        self.assertEqual(entry["path"], "a.cpp")
        self.assertTrue(os.path.isdir(parent))

    def test_save_result_reraises_when_parent_missing(self):
        from unittest import mock
        cfg = {"root": str(self.root),
               "stage_dir": str(self.root / ".standardize")}
        with mock.patch("os.makedirs", side_effect=OSError("denied")):
            with self.assertRaises(OSError):
                staging.save_result(cfg, "a.cpp", b"x",
                                    staging.sha256_hex(b"y"), 0o644)

    def test_write_meta_creates_stage_root(self):
        meta = staging.write_meta(self.cfg, [])
        self.assertTrue(os.path.isfile(meta))

    def test_read_meta_invalid_json_and_structure(self):
        os.makedirs(self.cfg["stage_dir"], exist_ok=True)
        path = os.path.join(self.cfg["stage_dir"], "meta.json")
        with open(path, "w", encoding="utf-8") as stream:
            stream.write("not json")
        with self.assertRaises(StandardizeError):
            staging.read_meta(self.cfg)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write('{"files": "bad"}')
        with self.assertRaises(StandardizeError):
            staging.read_meta(self.cfg)

    def test_apply_stage_missing_staged_file_raises(self):
        self._stage()
        os.remove(os.path.join(self.cfg["stage_dir"], "stage", "a.cpp"))
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)

    def test_apply_stage_missing_source_is_conflict(self):
        self._stage()
        self.source.unlink()
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)

    def test_apply_stage_write_failure_cleans_temporary_file(self):
        from unittest import mock
        self._stage()
        original_replace = os.replace

        def failing_replace(source, target):
            raise OSError("locked")

        with mock.patch("os.replace", side_effect=failing_replace):
            with self.assertRaises(StandardizeError):
                staging.apply_stage(self.cfg)
        self.assertFalse(
            os.path.exists(str(self.source) + ".standardize-tmp"))
        self.assertEqual(original_replace, os.replace)

    def test_apply_stage_write_failure_before_temporary_file(self):
        import builtins
        from unittest import mock
        self._stage()
        real_open = builtins.open

        def failing_open(path, mode="r", *args, **kwargs):
            if isinstance(path, str) and path.endswith(".standardize-tmp") \
                    and "w" in mode:
                raise OSError("denied")
            return real_open(path, mode, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=failing_open):
            with self.assertRaises(StandardizeError):
                staging.apply_stage(self.cfg)

    def test_save_result_reuses_existing_parent_directory(self):
        staging.save_result(self.cfg, "a.cpp", b"x",
                            staging.sha256_hex(b"y"), 0o644)
        entry = staging.save_result(self.cfg, "a.cpp", b"z",
                                    staging.sha256_hex(b"y"), 0o644)
        self.assertEqual(entry["path"], "a.cpp")

    def test_write_meta_records_report_only(self):
        mode = os.stat(str(self.source)).st_mode
        entry = staging.save_result(
            self.cfg, "a.cpp", b"int  a;\n",
            staging.sha256_hex(b"int a;\n"), mode)
        report_only = [{"path": "b.cpp", "original_sha256": "orig",
                        "reported_sha256": "reported", "stages": {}}]
        staging.write_meta(self.cfg, [entry], [], report_only)
        meta = staging.read_meta(self.cfg)
        self.assertEqual(meta["report_only"], report_only)
        self.assertEqual(meta["files"][0]["path"], "a.cpp")

    def test_write_meta_defaults_report_only_empty(self):
        staging.write_meta(self.cfg, [])
        meta = staging.read_meta(self.cfg)
        self.assertEqual(meta["report_only"], [])

    def test_apply_stage_ignores_report_only_entries(self):
        staging.write_meta(
            self.cfg, [], [],
            [{"path": "b.cpp", "original_sha256": "x",
              "reported_sha256": "y", "stages": {}}])
        self.assertEqual(staging.apply_stage(self.cfg), 0)
        self.assertEqual(self.source.read_bytes(), b"int a;\n")

    def test_apply_stage_rejects_old_meta_without_new_fields(self):
        self._stage()
        # 旧格式没有 report_only：内部暂存格式不做向后兼容，必须拒绝。
        path = os.path.join(self.cfg["stage_dir"], "meta.json")
        with open(path, "w", encoding="utf-8") as stream:
            json.dump({
                "version": staging.META_VERSION,
                "root": str(self.root),
                "files": [{
                    "path": "a.cpp",
                    "original_sha256": staging.sha256_hex(b"int a;\n"),
                    "result_sha256": staging.sha256_hex(b"int  a;\n"),
                    "mode": os.stat(str(self.source)).st_mode,
                }],
                "failed": [],
            }, stream)
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)
        self.assertEqual(self.source.read_text(encoding="utf-8"), "int a;\n")

    def test_apply_stage_rejects_meta_from_another_project(self):
        self._stage()
        path = os.path.join(self.cfg["stage_dir"], "meta.json")
        with open(path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
        data["root"] = str(self.root.parent)
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)

    def _write_raw_meta(self, files):
        """直接写任意结构的 meta.json（模拟损坏/被篡改的暂存区）。"""
        os.makedirs(self.cfg["stage_dir"], exist_ok=True)
        path = os.path.join(self.cfg["stage_dir"], "meta.json")
        with open(path, "w", encoding="utf-8") as stream:
            json.dump({"version": staging.META_VERSION,
                       "root": str(self.root), "files": files,
                       "report_only": [], "failed": []}, stream)

    def test_apply_stage_rejects_path_escaping_project_root(self):
        outside = self.root.parent / "standardize-evil-escape.cpp"
        self._write_raw_meta([{
            "path": "../standardize-evil-escape.cpp",
            "original_sha256": "x", "result_sha256": "y", "mode": 420}])
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)
        self.assertFalse(outside.exists())

    def test_apply_stage_rejects_absolute_path_in_meta(self):
        outside = self.root.parent / "standardize-evil-abs.cpp"
        self._write_raw_meta([{
            "path": str(outside),
            "original_sha256": "x", "result_sha256": "y", "mode": 420}])
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)
        self.assertFalse(outside.exists())

    def _symlink(self, target, link):
        """创建指向 target 的符号链接；平台不支持时返回 False。"""
        try:
            os.symlink(str(target), str(link))
        except (OSError, NotImplementedError, AttributeError):
            return False
        return True

    def test_apply_stage_rejects_symlink_escape_in_meta(self):
        outside = self.root.parent / "standardize-evil-link-target"
        os.makedirs(str(outside), exist_ok=True)
        if not self._symlink(outside, self.root / "link"):
            return
        escaped = outside / "escaped.cpp"
        self._write_raw_meta([{
            "path": "link/escaped.cpp",
            "original_sha256": "x", "result_sha256": "y", "mode": 420}])
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)
        self.assertFalse(escaped.exists())

    def test_stage_dir_symlink_escape_is_rejected(self):
        outside = self.root.parent / "standardize-evil-stage"
        os.makedirs(str(outside), exist_ok=True)
        if not self._symlink(outside, self.root / ".standardize"):
            return
        with self.assertRaises(StandardizeError):
            staging.clear_stage(self.cfg)
        self.assertTrue(os.path.isdir(str(outside)))

    def test_apply_stage_rejects_malformed_metadata(self):
        variants = [
            ["not-a-dict"],
            [{"original_sha256": "x", "result_sha256": "y", "mode": 420}],
            [{"path": ".", "original_sha256": "x",
              "result_sha256": "y", "mode": 420}],
            [{"path": "a.cpp", "result_sha256": "y", "mode": 420}],
            [{"path": "a.cpp", "original_sha256": "x",
              "result_sha256": "y", "mode": "bad"}],
        ]
        for files in variants:
            self._write_raw_meta(files)
            with self.assertRaises(StandardizeError):
                staging.apply_stage(self.cfg)

    def test_apply_stage_refuses_run_with_failed_files(self):
        staging.write_meta(self.cfg, [], [{"path": "a.cpp", "error": "boom"}])
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)


if __name__ == "__main__":
    unittest.main()
