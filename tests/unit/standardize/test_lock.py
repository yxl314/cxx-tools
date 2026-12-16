# -*- coding: utf-8 -*-
"""standardize 项目级运行锁的单元测试（R3S-4）。"""

import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from cxx_tools.common.lock import FileLock
from cxx_tools.standardize import cli, lock
from cxx_tools.standardize.errors import StandardizeError


def _noop_extension():
    """返回一个不产生任何改动的外部命令扩展。"""
    return {
        "name": "noop",
        "check": [sys.executable, "-c", "pass"],
        "apply": [sys.executable, "-c", "pass"],
        "timeout_sec": 300,
    }


class TestProjectLock(unittest.TestCase):
    """同一项目的第二个实例被拒；锁随运行结束释放。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = {
            "root": str(self.root),
            "stage_dir": str(self.root / ".standardize"),
            "build_dir": str(self.root / "build"),
            "diff": str(self.root / "standardize.diff"),
            "format": False,
            "tidy": False,
            "extensions": [_noop_extension()],
        }
        self._locks = []

    def tearDown(self):
        # Windows 上仍打开的锁文件句柄会阻止临时目录删除（CRT 打开文件不带
        # FILE_SHARE_DELETE），所以要在 cleanup 之前释放本次测试持有的锁。
        for held in self._locks:
            held.release()
        self._locks.clear()
        self._tmp.cleanup()

    def _hold_lock(self):
        """在标准锁文件上手动画一把锁，模拟另一个实例。"""
        held = FileLock(lock.lock_path(self.cfg), "project").acquire()
        self._locks.append(held)
        return held

    def test_lock_file_lives_in_project_root(self):
        self.assertEqual(lock.lock_path(self.cfg),
                         str(self.root / lock.LOCK_FILE_NAME))

    def test_run_rejects_concurrent_instance(self):
        self._hold_lock()
        with self.assertRaises(StandardizeError) as caught:
            cli.run(self.cfg)
        message = str(caught.exception)
        self.assertIn("already running", message)
        self.assertIn(lock.LOCK_FILE_NAME, message)

    def test_apply_rejects_concurrent_instance(self):
        self._hold_lock()
        with self.assertRaises(StandardizeError) as caught:
            cli.apply(self.cfg, False)
        self.assertIn("already running", str(caught.exception))

    def test_run_releases_lock_for_next_run_and_records_pid(self):
        self.assertEqual(cli.run(self.cfg), 0)
        # 锁已释放：同一项目可以马上再跑一次。
        self.assertEqual(cli.run(self.cfg), 0)
        path = Path(lock.lock_path(self.cfg))
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding="utf-8").strip(),
                         str(os.getpid()))

    def test_apply_releases_lock_for_next_run(self):
        self.assertEqual(cli.apply(self.cfg, False), 0)
        self.assertEqual(cli.run(self.cfg), 0)

    def _write_config(self):
        """写一份能让 --rename 走到加锁点的最小配置。"""
        config_path = self.root / "standardize.toml"
        config_path.write_text('[standardize]\npaths = ["."]\n',
                               encoding="utf-8")
        return config_path

    def test_rename_rejects_concurrent_instance(self):
        """H2：--rename 必须与 run/apply 共用项目锁。"""
        self._hold_lock()
        config_path = self._write_config()
        stderr = io.StringIO()
        # 配置没写 [project].root 时 standardize 用 cwd 作为项目根；测试必须
        # chdir 到临时项目，否则锁会落在仓库根（并在仓库根写锁文件）。
        with contextlib.chdir(str(self.root)), \
                contextlib.redirect_stderr(stderr):
            code = cli.main(["-c", str(config_path), "--rename"])
        self.assertEqual(code, 2)
        self.assertIn("already running", stderr.getvalue())

    def test_rename_holds_lock_while_running(self):
        """H2：改名运行期间 .cxx-standardize.lock 被持有，结束后释放。"""
        config_path = self._write_config()
        seen = {}

        def fake_run(cfg, apply_mode):
            path = lock.lock_path(cfg)
            seen["path"] = path
            seen["exists"] = os.path.isfile(path)
            seen["pid"] = Path(path).read_text(encoding="utf-8").strip()
            return 0

        with mock.patch.object(cli.rename, "run", side_effect=fake_run):
            stderr = io.StringIO()
            with contextlib.chdir(str(self.root)), \
                    contextlib.redirect_stderr(stderr):
                code = cli.main(["-c", str(config_path), "--rename"])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(os.path.realpath(seen["path"]),
                         os.path.realpath(lock.lock_path(self.cfg)))
        self.assertTrue(seen["exists"])
        self.assertEqual(seen["pid"], str(os.getpid()))
        # 锁文件在临时项目根、不在仓库根；且结束后已释放。
        self.assertTrue(
            os.path.isfile(os.path.join(str(self.root),
                                        lock.LOCK_FILE_NAME)))
        held = FileLock(lock.lock_path(self.cfg), "project").acquire()
        held.release()


if __name__ == "__main__":
    unittest.main()
