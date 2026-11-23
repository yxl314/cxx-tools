# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 新鲜度判断的用例。"""

import os
import tempfile
import unittest
from pathlib import Path

from cxx_tools.common.compile_db import (check_staleness, find_stale_input,
                                         format_staleness)
from tests.support.audit.project import write_text


class TestStaleness(unittest.TestCase):
    """编译数据库与项目文件的新鲜度比对。"""

    def test_stale_database_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            old = db.stat().st_mtime - 1000
            os.utime(db, (old, old))
            source = write_text(root / "a.cpp", "int a;\n")
            info = check_staleness(db, [source])
        self.assertTrue(info.stale)
        self.assertEqual(info.newest_path, source)
        self.assertIsNotNone(info.newest_mtime)

    def test_fresh_database_is_not_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            source = write_text(root / "a.cpp", "int a;\n")
            future = db.stat().st_mtime + 1000
            os.utime(db, (future, future))
            info = check_staleness(db, [source])
        self.assertFalse(info.stale)

    def test_missing_database_is_not_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            info = check_staleness(root / "missing.json", [])
        self.assertFalse(info.stale)
        self.assertIsNone(info.db_mtime)

    def test_newest_input_is_reported_even_when_database_is_fresh(self):
        # check_staleness 的契约包含 newest_path/newest_mtime（即使不陈旧），
        # 共享扫描核心不能把它优化掉。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            source = write_text(root / "a.cpp", "int a;\n")
            future = db.stat().st_mtime + 1000
            os.utime(db, (future, future))
            info = check_staleness(db, [source])
            source_mtime = source.stat().st_mtime
        self.assertFalse(info.stale)
        self.assertEqual(info.newest_path, source)
        self.assertEqual(info.newest_mtime, source_mtime)

    def test_format_staleness_mentions_paths_and_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "compile_commands.json"
            write_text(db, "[]\n")
            old = db.stat().st_mtime - 1000
            os.utime(db, (old, old))
            source = write_text(root / "a.cpp", "int a;\n")
            info = check_staleness(db, [source])
            message = format_staleness(info, db)
        self.assertIn("可能过期", message)
        self.assertIn(str(db), message)
        self.assertIn("项目文件", message)


class TestFindStaleInput(unittest.TestCase):
    """``find_stale_input`` 的单个路径契约（与 check_staleness 共享扫描）。"""

    def _fixture(self, root, stale_sources):
        """写数据库并返回 (db, 源文件列表)；stale_sources 中的文件比库新。

        Args:
            root (Path): 临时目录。
            stale_sources (tuple[bool, ...]): 每个源文件是否比数据库新。

        Returns:
            tuple[Path, list[Path]]: 数据库路径与源文件列表。
        """
        db = root / "compile_commands.json"
        write_text(db, "[]\n")
        base = db.stat().st_mtime
        sources = []
        for index, stale in enumerate(stale_sources):
            source = write_text(root / ("a{0}.cpp".format(index)), "int a;\n")
            offset = 1000 if stale else -1000
            os.utime(source, (base + offset, base + offset))
            sources.append(source)
        return db, sources

    def test_returns_none_when_database_is_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, sources = self._fixture(Path(tmp), (False, False))
            self.assertIsNone(find_stale_input(db, sources))

    def test_returns_newest_newer_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, sources = self._fixture(Path(tmp), (True, True))
            newest = max(sources, key=lambda path: path.stat().st_mtime)
            self.assertEqual(find_stale_input(db, sources), newest)

    def test_missing_database_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(
                find_stale_input(root / "missing.json", []))

    def test_database_in_input_list_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, sources = self._fixture(Path(tmp), (True,))
            result = find_stale_input(db, [db] + sources)
        self.assertNotEqual(result, db)
        self.assertEqual(result, sources[0])

    def test_agrees_with_check_staleness(self):
        # 两个公开函数返回契约不同，但对"哪个文件更新"的判定必须一致
        # （共享同一个扫描核心）。
        with tempfile.TemporaryDirectory() as tmp:
            db, sources = self._fixture(Path(tmp), (True, False))
            info = check_staleness(db, sources)
            stale = find_stale_input(db, sources)
        self.assertTrue(info.stale)
        self.assertEqual(stale, info.newest_path)


if __name__ == "__main__":
    unittest.main()
