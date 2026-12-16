# -*- coding: utf-8 -*-
"""standardize/staging 的单元测试。"""

from pathlib import Path
import json
import os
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

    def test_clear_stage_refuses_directory_with_build_artifacts(self):
        """R3S-2：stage_dir 误配成 build 时不得删除既有构建产物。"""
        build = self.root / "build"
        os.makedirs(str(build))
        artifact = build / "CMakeCache.txt"
        artifact.write_text("CMAKE_CACHEFILE_DIR:INTERNAL=\n",
                            encoding="utf-8")
        cfg = {"root": str(self.root), "stage_dir": str(build)}
        with self.assertRaises(StandardizeError) as caught:
            staging.clear_stage(cfg)
        message = str(caught.exception)
        self.assertIn("not a cxx-standardize stage area", message)
        self.assertTrue(artifact.is_file())
        self.assertTrue(build.is_dir())

    def test_clear_stage_removes_empty_directory(self):
        """空目录没有数据可丢，仍按"从头开始"语义清掉。"""
        os.makedirs(str(self.root / ".standardize"))
        staging.clear_stage(self.cfg)
        self.assertFalse((self.root / ".standardize").exists())

    def test_clear_stage_removes_rename_only_artifact_directory(self):
        """rename 模式写进 stage_dir 的日志/备份也应被识别为工具产物。"""
        os.makedirs(str(self.root / ".standardize"))
        (self.root / ".standardize" / "rename-compile.log").write_text(
            "log\n", encoding="utf-8")
        staging.clear_stage(self.cfg)
        self.assertFalse((self.root / ".standardize").exists())

    def test_stage_area_detection_is_order_independent(self):
        """识别结果不能依赖 ``os.listdir`` 顺序。

        旧实现遇到"第一个名字不是工具产物"就立刻拒绝，但遇到标记（``stage/``
        或 ``meta.json``）就立刻接受：同一个目录在不同文件系统上可能得到相反
        结论——一次拒绝误删，一次把用户文件当工具产物删掉。
        """
        from unittest import mock
        stage = self.root / ".standardize"
        os.makedirs(str(stage / "stage"))
        (stage / "notes.txt").write_text("user file\n", encoding="utf-8")
        for order in (["stage", "notes.txt"], ["notes.txt", "stage"]):
            with mock.patch("os.listdir", return_value=order):
                self.assertFalse(staging._is_stage_area(str(stage)))

    def test_stage_area_with_only_tool_artifacts_is_recognized(self):
        """正常暂存区（meta.json + stage/ + rename-* 产物）仍要能清空。"""
        from unittest import mock
        stage = self.root / ".standardize"
        os.makedirs(str(stage / "stage"))
        (stage / "meta.json").write_text("{}\n", encoding="utf-8")
        (stage / "rename-compile.log").write_text("log\n", encoding="utf-8")
        (stage / "rename-backup").mkdir()
        for order in (["stage", "meta.json", "rename-compile.log",
                       "rename-backup"],
                      ["rename-backup", "rename-compile.log", "meta.json",
                       "stage"]):
            with mock.patch("os.listdir", return_value=order):
                self.assertTrue(staging._is_stage_area(str(stage)))

    def test_stage_area_rejects_unknown_rename_named_user_file(self):
        """M6：任意 ``rename-*`` 不再是"本工具产物"，误配目录不得被删。"""
        stage = self.root / ".standardize"
        os.makedirs(str(stage))
        user_file = stage / "rename-notes.md"
        user_file.write_text("user notes\n", encoding="utf-8")
        self.assertFalse(staging._is_stage_area(str(stage)))
        with self.assertRaises(StandardizeError) as caught:
            staging.clear_stage(self.cfg)
        self.assertIn("not a cxx-standardize stage area",
                      str(caught.exception))
        self.assertTrue(user_file.is_file())

    def test_stage_area_rejects_unknown_rename_file_next_to_stage_dir(self):
        """有 ``stage/`` 标记也不能放行未知的 ``rename-*`` 用户文件。"""
        stage = self.root / ".standardize"
        os.makedirs(str(stage / "stage"))
        user_file = stage / "rename.sh"
        user_file.write_text("#!/bin/sh\n", encoding="utf-8")
        self.assertFalse(staging._is_stage_area(str(stage)))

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
        leftovers = [name for name in os.listdir(str(self.root))
                     if ".cxx-standardize-" in name]
        self.assertEqual(leftovers, [])
        self.assertEqual(original_replace, os.replace)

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

    def _stage_pair(self):
        """暂存 a.cpp / b.cpp 两个可应用文件，返回 (a 路径, b 路径)。"""
        targets = []
        entries = []
        for name in ("a.cpp", "b.cpp"):
            target = self.root / name
            target.write_bytes(("int {0};\n".format(name[0])).encode())
            original = target.read_bytes()
            entry = staging.save_result(
                self.cfg, name, original.replace(b"int ", b"int  "),
                staging.sha256_hex(original),
                os.stat(str(target)).st_mode)
            targets.append(target)
            entries.append(entry)
        staging.write_meta(self.cfg, entries, [])
        return targets

    def test_apply_stage_prepare_failure_keeps_all_sources(self):
        # 缺陷 S8：写入阶段中途失败不能留下半应用源码。准备临时文件阶段
        # 失败时一个源码都不应被改动，临时文件必须清理干净。
        from unittest import mock
        a_source, b_source = self._stage_pair()
        real_write = staging._write_temp_file

        def failing_write(path, data, mode):
            if path == str(b_source):
                raise OSError("denied")
            return real_write(path, data, mode)

        with mock.patch.object(staging, "_write_temp_file",
                               side_effect=failing_write):
            with self.assertRaises(StandardizeError):
                staging.apply_stage(self.cfg)
        self.assertEqual(a_source.read_bytes(), b"int a;\n")
        self.assertEqual(b_source.read_bytes(), b"int b;\n")
        leftovers = [name for name in os.listdir(str(self.root))
                     if ".cxx-standardize-" in name]
        self.assertEqual(leftovers, [])

    def test_apply_stage_replace_failure_rolls_back_written_files(self):
        # 提交阶段第二个文件失败：第一个已替换的文件必须按原始字节回滚。
        from unittest import mock
        a_source, b_source = self._stage_pair()
        real_replace = os.replace
        calls = []

        def failing_replace(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("read-only mount")
            real_replace(source, target)

        with mock.patch("os.replace", side_effect=failing_replace):
            with self.assertRaises(StandardizeError) as caught:
                staging.apply_stage(self.cfg)
        self.assertIn("rolled back", str(caught.exception))
        self.assertEqual(a_source.read_bytes(), b"int a;\n")
        self.assertEqual(b_source.read_bytes(), b"int b;\n")
        leftovers = [name for name in os.listdir(str(self.root))
                     if ".cxx-standardize-" in name]
        self.assertEqual(leftovers, [])

    def test_apply_stage_reports_rollback_failure(self):
        # 回滚本身失败时错误信息必须点出哪些文件没能恢复，不能静默吞掉。
        from unittest import mock
        a_source, _b_source = self._stage_pair()
        real_replace = os.replace
        calls = []

        def failing_replace(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("read-only mount")
            real_replace(source, target)

        with mock.patch("os.replace", side_effect=failing_replace), \
                mock.patch.object(staging, "write_file_atomic",
                                  side_effect=OSError("rollback denied")):
            with self.assertRaises(StandardizeError) as caught:
                staging.apply_stage(self.cfg)
        self.assertIn("rollback failed for: a.cpp", str(caught.exception))

    def test_materialize_check_view_does_not_follow_symlinks(self):
        # 缺陷 S10：copytree 默认跟随符号链接，会把链接目标内容复制进视图。
        os.makedirs(str(self.root / "real"))
        (self.root / "real" / "src.cpp").write_text(
            "int a;\n", encoding="utf-8")
        if not self._symlink(self.root / "real", self.root / "link"):
            return
        cfg = {"root": str(self.root),
               "stage_dir": str(self.root / ".standardize"),
               "build_dir": str(self.root / "build"),
               "diff": str(self.root / "standardize.diff")}
        temp_dir, view_root = staging.materialize_check_view(cfg, [])
        try:
            copied = os.path.join(view_root, "link")
            # 以符号链接形式复制（symlinks=False 时会被替换成实体目录）。
            self.assertTrue(os.path.islink(copied))
            self.assertEqual(os.path.realpath(copied),
                             os.path.realpath(str(self.root / "real")))
        finally:
            import shutil
            shutil.rmtree(temp_dir, ignore_errors=True)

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

    def test_apply_stage_rejects_symlink_escape_with_matching_hashes(self):
        """M6：meta 路径经项目内符号链接指向根外，且暂存内容/hash 都合法时
        仍必须在写盘前拒绝（realpath 越界护栏）。"""
        import shutil
        outside = self.root.parent / (self.root.name + "-escape")
        os.makedirs(str(outside))
        self.addCleanup(shutil.rmtree, str(outside), True)
        target = outside / "escaped.cpp"
        original = b"int original;\n"
        target.write_bytes(original)
        if not self._symlink(outside, self.root / "link"):
            return
        entry = staging.save_result(
            self.cfg, os.path.join("link", "escaped.cpp"),
            b"int modified;\n", staging.sha256_hex(original),
            os.stat(str(target)).st_mode)
        staging.write_meta(self.cfg, [entry], [])
        with self.assertRaises(StandardizeError) as caught:
            staging.apply_stage(self.cfg)
        self.assertIn("after resolving links", str(caught.exception))
        self.assertEqual(target.read_bytes(), original)

    def test_stage_dir_symlink_escape_is_rejected(self):
        outside = self.root.parent / "standardize-evil-stage"
        os.makedirs(str(outside), exist_ok=True)
        if not self._symlink(outside, self.root / ".standardize"):
            return
        with self.assertRaises(StandardizeError):
            staging.clear_stage(self.cfg)
        self.assertTrue(os.path.isdir(str(outside)))

    def test_apply_stage_clears_readonly_target_before_replace(self):
        """V15：提交阶段在 os.replace 前清目标只读位（Windows 分支）。"""
        from unittest import mock
        self._stage()
        with mock.patch.object(
                staging, "_clear_readonly_target") as clear, \
                mock.patch.object(staging.os, "replace") as replace:
            staging.apply_stage(self.cfg)
        clear.assert_called_with(str(self.source))
        replace.assert_called_once()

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

    def test_apply_stage_rejects_invalid_meta_mode(self):
        """L1：被破坏的 meta mode（0/负数/越界）必须在写盘前拒绝。"""
        for mode in (0, -1, 0o200000):
            with self.subTest(mode=mode):
                self._write_raw_meta([{
                    "path": "a.cpp", "original_sha256": "x",
                    "result_sha256": "y", "mode": mode}])
                with self.assertRaises(StandardizeError) as caught:
                    staging.apply_stage(self.cfg)
                self.assertIn("invalid mode", str(caught.exception))
                self.assertEqual(self.source.read_bytes(), b"int a;\n")

    def test_apply_stage_refuses_run_with_failed_files(self):
        staging.write_meta(self.cfg, [], [{"path": "a.cpp", "error": "boom"}])
        with self.assertRaises(StandardizeError):
            staging.apply_stage(self.cfg)


class TestRemoveFileReadOnly(unittest.TestCase):
    """失败路径的临时文件清理与只读目标替换的 Windows 分支。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_remove_file_clears_windows_readonly_bit(self):
        """跨平台用 mock 验证降级路径：首删失败 → chmod S_IWRITE → 再删。"""
        from unittest import mock
        import stat
        target = self.root / "ro.tmp"
        target.write_bytes(b"x")
        real_unlink = os.unlink
        calls = []

        def fake_unlink(path):
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError("read-only")
            return real_unlink(path)

        with mock.patch.object(
                staging.host, "is_windows", return_value=True), \
                mock.patch.object(staging.os, "unlink",
                                  side_effect=fake_unlink), \
                mock.patch.object(staging.os, "chmod") as chmod:
            staging._remove_file(str(target))
        chmod.assert_called_once_with(str(target), stat.S_IWRITE)
        self.assertEqual(len(calls), 2)
        self.assertFalse(target.exists())

    def test_remove_file_does_not_chmod_posix(self):
        """POSIX 上不做额外的 chmod 降级（只读位不阻止 unlink）。"""
        from unittest import mock
        target = self.root / "missing.tmp"
        with mock.patch.object(
                staging.host, "is_windows", return_value=False), \
                mock.patch.object(staging.os, "chmod") as chmod:
            staging._remove_file(str(target))
        chmod.assert_not_called()

    def test_clear_readonly_target_skips_posix(self):
        """POSIX 上 ``_clear_readonly_target`` 不 chmod（只读位不影响替换）。"""
        from unittest import mock
        target = self.root / "ro.cpp"
        target.write_bytes(b"x")
        with mock.patch.object(
                staging.host, "is_windows", return_value=False), \
                mock.patch.object(staging.os, "chmod") as chmod:
            self.assertFalse(staging._clear_readonly_target(str(target)))
        chmod.assert_not_called()

    def test_clear_readonly_target_clears_windows_readonly_bit(self):
        """Windows 分支：目标没有写位时先 chmod S_IWRITE。"""
        from unittest import mock
        import stat
        target = self.root / "ro.cpp"
        target.write_bytes(b"x")
        os.chmod(str(target), stat.S_IREAD)
        try:
            with mock.patch.object(
                    staging.host, "is_windows", return_value=True), \
                    mock.patch.object(staging.os, "chmod") as chmod:
                self.assertTrue(staging._clear_readonly_target(str(target)))
            chmod.assert_called_once_with(str(target), stat.S_IWRITE)
        finally:
            # chmod 被 mock，Windows 上文件仍是只读：临时目录清理前恢复写位。
            os.chmod(str(target), stat.S_IWRITE)

    def test_write_file_atomic_clears_readonly_target_before_replace(self):
        """V15：Windows 上先清只读属性，再 os.replace（顺序可断言）。"""
        from unittest import mock
        target = self.root / "ro.cpp"
        target.write_bytes(b"old\n")
        calls = []
        with mock.patch.object(
                staging, "_clear_readonly_target",
                side_effect=lambda path: calls.append("clear")), \
                mock.patch.object(
                    staging.os, "replace",
                    side_effect=lambda source, dest: calls.append("replace")):
            staging.write_file_atomic(str(target), b"new\n", 0o644)
        self.assertEqual(calls, ["clear", "replace"])

    @unittest.skipUnless(os.name == "nt",
                         "只读属性语义仅 Windows 可验证")
    def test_readonly_target_is_replaced_on_windows(self):
        """真实 Windows：只读源文件也能写回，源码更新且无临时文件残留。"""
        import stat
        target = self.root / "ro.cpp"
        target.write_bytes(b"old\n")
        os.chmod(str(target), stat.S_IREAD)
        mode = os.stat(str(target)).st_mode
        staging.write_file_atomic(str(target), b"new\n", mode)
        self.assertEqual(target.read_bytes(), b"new\n")
        leftovers = [name for name in os.listdir(str(self.root))
                     if name.startswith(".cxx-standardize-")]
        self.assertEqual([], leftovers)
        # 替换后文件继承源文件的只读属性：清理临时目录前恢复写位。
        os.chmod(str(target), stat.S_IWRITE)


if __name__ == "__main__":
    unittest.main()
