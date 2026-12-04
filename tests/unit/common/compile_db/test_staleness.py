# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 新鲜度判断的用例。"""

import os
import unittest

from cxx_tools.common.compile_db.staleness import (check_staleness,
                                                   find_stale_input,
                                                   format_staleness)
from tests.support.audit.project import write_text
from tests.support.common import TempRootCase


class TestStaleness(TempRootCase):
    """编译数据库与项目文件的新鲜度比对。"""

    def _fixture(self, database_offset):
        """写数据库与 a.cpp，并按偏移调整数据库 mtime。

        Args:
            database_offset (float): 数据库 mtime 相对 a.cpp 的秒偏移；
                负数表示数据库比源文件旧。

        Returns:
            tuple[Path, Path]: ``(db, source)``。
        """
        db = self.root / "compile_commands.json"
        write_text(db, "[]\n")
        source = write_text(self.root / "a.cpp", "int a;\n")
        base = source.stat().st_mtime
        os.utime(db, (base + database_offset, base + database_offset))
        return db, source

    def test_stale_database_is_detected(self):
        db, source = self._fixture(-1000)
        info = check_staleness(db, [source])
        self.assertTrue(info.stale)
        self.assertEqual(info.newest_path, source)
        self.assertIsNotNone(info.newest_mtime)

    def test_fresh_database_is_not_stale(self):
        db, source = self._fixture(1000)
        info = check_staleness(db, [source])
        self.assertFalse(info.stale)

    def test_missing_database_is_not_stale(self):
        info = check_staleness(self.root / "missing.json", [])
        self.assertFalse(info.stale)
        self.assertIsNone(info.db_mtime)

    def test_newest_input_is_reported_even_when_database_is_fresh(self):
        # check_staleness 的契约包含 newest_path/newest_mtime（即使不陈旧），
        # 共享扫描核心不能把它优化掉。
        db, source = self._fixture(1000)
        info = check_staleness(db, [source])
        source_mtime = source.stat().st_mtime
        self.assertFalse(info.stale)
        self.assertEqual(info.newest_path, source)
        self.assertEqual(info.newest_mtime, source_mtime)

    def test_format_staleness_mentions_paths_and_times(self):
        db, source = self._fixture(-1000)
        info = check_staleness(db, [source])
        message = format_staleness(info, db)
        self.assertIn("可能过期", message)
        self.assertIn(str(db), message)
        self.assertIn("项目文件", message)


class TestFindStaleInput(TempRootCase):
    """``find_stale_input`` 的单个路径契约（与 check_staleness 共享扫描）。"""

    def _fixture(self, stale_sources):
        """写数据库与源文件，stale_sources 中的文件按标记比数据库新/旧。

        Args:
            stale_sources (tuple[bool, ...]): 每个源文件是否比数据库新。

        Returns:
            tuple[Path, list[Path]]: 数据库路径与源文件列表。
        """
        db = self.root / "compile_commands.json"
        write_text(db, "[]\n")
        base = db.stat().st_mtime
        sources = []
        for index, stale in enumerate(stale_sources):
            source = write_text(self.root / ("a{0}.cpp".format(index)),
                                "int a;\n")
            offset = 1000 if stale else -1000
            os.utime(source, (base + offset, base + offset))
            sources.append(source)
        return db, sources

    def test_returns_none_when_database_is_fresh(self):
        db, sources = self._fixture((False, False))
        self.assertIsNone(find_stale_input(db, sources))

    def test_returns_newest_newer_input(self):
        db, sources = self._fixture((True, True))
        newest = max(sources, key=lambda path: path.stat().st_mtime)
        self.assertEqual(find_stale_input(db, sources), newest)

    def test_missing_database_returns_none(self):
        self.assertIsNone(find_stale_input(self.root / "missing.json", []))

    def test_database_in_input_list_is_skipped(self):
        db, sources = self._fixture((True,))
        result = find_stale_input(db, [db] + sources)
        self.assertNotEqual(result, db)
        self.assertEqual(result, sources[0])

    def test_agrees_with_check_staleness(self):
        # 两个公开函数返回契约不同，但对"哪个文件更新"的判定必须一致
        # （共享同一个扫描核心）。
        db, sources = self._fixture((True, False))
        info = check_staleness(db, sources)
        stale = find_stale_input(db, sources)
        self.assertTrue(info.stale)
        self.assertEqual(stale, info.newest_path)


if __name__ == "__main__":
    unittest.main()
