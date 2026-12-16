# -*- coding: utf-8 -*-
"""clean 阶段的安全边界回归：链接、项目锁与 dry-run 口径。

覆盖四类真实缺陷：

- clean 保留 ``output.dir`` 日志目录时穿过符号链接/junction，把清理目标**之
  外**（链接目标里）的文件删掉；
- ``output.dir`` 正好等于清理目标时连同本进程正在持有的项目锁一起删除：
  POSIX 上第二个实例会新建锁文件并成功加锁，项目级互斥失效；Windows 上删
  除打开中的锁文件还会让 clean 阶段直接失败；
- Windows junction 被 ``shutil.rmtree`` 当成普通目录递归进去，删掉链接目标
  的内容；
- ``--dry-run`` 把已存在的字面路径（名字里含 ``*?[``）当 glob 展示匹配数，
  执行时却按字面删除，两者口径不一致。
"""

from pathlib import Path
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock


from cxx_tools.ci import stages
from cxx_tools.ci.lock import LockError, ProjectLock, lock_path_for


class _CleanCase(unittest.TestCase):
    """临时项目根、配置构造与 clean 调用。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._locks = []

    def tearDown(self):
        # Windows 上未释放的锁文件句柄会阻止临时目录删除，先释放再清理。
        for held in self._locks:
            held.release()
        self._locks.clear()
        self._tmp.cleanup()

    def _cfg(self, clean_targets, log_dir=None):
        return {
            "root": str(self.root),
            "source": str(self.root / "src"),
            "build": str(self.root / "build"),
            "clean_targets": [str(item) for item in clean_targets],
            "output": {"dir": str(log_dir or self.root / "ci-logs")},
            "test_project": None,
        }

    def _clean(self, cfg):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = stages.run_stage("clean", cfg, {}, 1)
        return ok, out.getvalue()


class TestCleanDoesNotFollowLinks(_CleanCase):
    """``output.dir`` 经链接才到达时，不跟随链接保留日志目录。"""

    @unittest.skipIf(os.name == "nt", "Windows 创建符号链接需要额外权限")
    def test_clean_keeps_target_untouched_when_log_dir_is_behind_link(self):
        build = self.root / "build"
        target = self.root / "target"
        (target / "logs").mkdir(parents=True)
        victim = target / "victim.txt"
        victim.write_text("keep me\n", encoding="utf-8")
        build.mkdir()
        link = build / "link"
        os.symlink(os.path.relpath(str(target), str(build)), str(link))

        ok, out = self._clean(self._cfg([build], log_dir=link / "logs"))

        self.assertTrue(ok)
        self.assertTrue(victim.is_file(), out)
        self.assertFalse(os.path.lexists(str(link)))
        # 明确告知"没有保留日志目录"，避免用户以为 gate 日志还在。
        self.assertIn("symbolic link", out)
        self.assertNotIn("kept log dir", out)

    def test_clean_still_keeps_real_nested_log_dir(self):
        """回归：真正的根内嵌套日志目录仍然保留（CI2-5 语义不变）。"""

        build = self.root / "build"
        log = build / "logs" / "gate" / "gate-01.log"
        log.parent.mkdir(parents=True)
        log.write_text("gate\n", encoding="utf-8")
        (build / "obj.o").write_text("x", encoding="utf-8")

        ok, out = self._clean(self._cfg([build], log_dir=build / "logs"))

        self.assertTrue(ok, out)
        self.assertTrue(log.is_file())
        self.assertFalse((build / "obj.o").exists())
        self.assertIn("kept log dir", out)


class TestCleanPreservesHeldLock(_CleanCase):
    """``output.dir`` 等于清理目标时，正在持有的项目锁不能被删。"""

    def test_held_lock_survives_clean_and_still_excludes_second_instance(self):
        build = self.root / "build"
        build.mkdir()
        artifact = build / "artifact.o"
        artifact.write_text("x", encoding="utf-8")
        cfg = self._cfg([build], log_dir=build)

        held = ProjectLock(cfg["output"]["dir"])
        self._locks.append(held)
        held.acquire()

        ok, out = self._clean(cfg)

        self.assertTrue(ok, out)
        self.assertFalse(artifact.exists())
        self.assertTrue(os.path.lexists(lock_path_for(str(build))),
                        "clean 删掉了正在持有的 .cxx-ci.lock")
        self.assertIn("kept lock file", out)
        # 互斥仍然有效：同一路径上的第二个实例必须被拒绝。
        second = ProjectLock(cfg["output"]["dir"])
        with self.assertRaises(LockError):
            second.acquire()

    def test_clean_without_held_lock_removes_target_completely(self):
        """回归：没有锁文件时行为不变（整个目标被删除并告警）。"""

        build = self.root / "build"
        (build / "logs").mkdir(parents=True)
        (build / "logs" / "x.log").write_text("x", encoding="utf-8")
        cfg = self._cfg([build], log_dir=build)

        ok, out = self._clean(cfg)

        self.assertTrue(ok, out)
        self.assertFalse(build.exists())
        self.assertIn("output.dir equals", out)


class TestRemoveEntryLinkSafety(unittest.TestCase):
    """Windows junction/重解析点必须按链接删除，不能递归进目标目录。"""

    def test_junction_is_removed_without_rmtree(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        entry = Path(tmp.name) / "junction"
        entry.mkdir()
        # 模拟 Windows junction：is_link 判定为真，但 os.path.islink 为假
        # （真实 Windows 上 junction 的 os.path.islink 就是 False）。
        with mock.patch.object(stages, "is_link", return_value=True), \
                mock.patch.object(stages, "remove_tree") as remove_tree, \
                mock.patch.object(stages.os, "remove") as remove:
            stages._remove_entry(str(entry))
        remove_tree.assert_not_called()
        remove.assert_called_once_with(str(entry))

    def test_junction_removal_falls_back_to_rmdir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        entry = Path(tmp.name) / "junction"
        entry.mkdir()
        # junction 不能 DeleteFile：os.remove 失败后退回 rmdir 删除重解析点。
        with mock.patch.object(stages, "is_link", return_value=True), \
                mock.patch.object(stages, "remove_tree") as remove_tree, \
                mock.patch.object(stages.os, "remove",
                                  side_effect=OSError("denied")), \
                mock.patch.object(stages.os, "rmdir") as rmdir:
            stages._remove_entry(str(entry))
        remove_tree.assert_not_called()
        rmdir.assert_called_once_with(str(entry))


class TestRemoveEntryUsesSharedRemoveHelper(unittest.TestCase):
    """C2：clean 的删除复用 common.fs.remove_tree 的只读清理与重试。"""

    def test_directory_removal_uses_remove_tree_helper(self):
        """目录删除走 remove_tree（Windows 只读属性清理 + 有限重试）。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        entry = Path(tmp.name) / "build"
        entry.mkdir()
        (entry / "a.obj").write_text("x", encoding="utf-8")
        with mock.patch.object(stages, "remove_tree") as remove_tree:
            stages._remove_entry(str(entry))
        remove_tree.assert_called_once_with(str(entry))

    def test_file_removal_uses_remove_tree_helper(self):
        """单文件删除同样走 remove_tree（只读文件先清属性再删）。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        entry = Path(tmp.name) / "a.obj"
        entry.write_text("x", encoding="utf-8")
        with mock.patch.object(stages, "remove_tree") as remove_tree:
            stages._remove_entry(str(entry))
        remove_tree.assert_called_once_with(str(entry))

    def _run_clean(self, cfg):
        """调用 clean 阶段并捕获输出（失败语义回归用）。"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = stages.run_stage("clean", cfg, {}, 1)
        return ok, out.getvalue()

    def test_remove_tree_permission_error_is_reported_by_clean(self):
        """POSIX 行为不变：删除失败仍以 OSError 收敛为 clean 阶段失败。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        entry = Path(tmp.name) / "build"
        entry.mkdir()
        cfg = {"root": tmp.name, "clean_targets": [str(entry)]}
        with mock.patch.object(stages, "remove_tree",
                               side_effect=PermissionError("denied")):
            ok, out = self._run_clean(cfg)
        self.assertFalse(ok)
        self.assertIn("cannot remove", out)
        self.assertTrue(entry.is_dir())

    @unittest.skipIf(os.name != "nt",
                     "Windows 只读属性阻止删除；POSIX 上删除只读文件不依赖写权限")
    def test_clean_removes_readonly_file_on_windows(self):
        """真机 Windows：构建目录里的只读文件也让 clean 删掉（回归 C2）。"""
        import stat
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        build = Path(tmp.name) / "build"
        build.mkdir()
        artifact = build / "a.obj"
        artifact.write_text("x", encoding="utf-8")
        os.chmod(str(artifact), stat.S_IREAD)
        cfg = {"root": tmp.name, "clean_targets": [str(build)]}
        ok, out = self._run_clean(cfg)
        self.assertTrue(ok, out)
        self.assertFalse(build.exists())


class TestJunctionCleanTargetDoesNotFollowLink(_CleanCase):
    """C4：clean 目标本身是 junction/目录链接时，不能为了保留日志目录递归进去。"""

    def test_junction_like_target_does_not_keep_log_dir(self):
        build = self.root / "build"
        (build / "logs").mkdir(parents=True)
        cfg = self._cfg([build], log_dir=build / "logs")
        real_is_link = stages.is_link
        with mock.patch.object(
                stages, "is_link",
                side_effect=lambda path: (os.path.abspath(path)
                                          == os.path.abspath(str(build))
                                          or real_is_link(path))):
            self.assertIsNone(stages._log_dir_to_preserve(cfg, str(build)))



class TestDryRunCleanLiteralPath(_CleanCase):
    """已存在的字面路径即使含通配字符，dry-run 也按字面显示。"""

    def test_dry_run_does_not_glob_existing_literal_path(self):
        literal = self.root / "build[1]"
        literal.mkdir()
        # 与 ``build[1]`` 同名的 glob 展开目标：dry-run 若按 glob 解释，会显示
        # ``build1``（1 个匹配）而执行期删的是字面目录 ``build[1]``。
        sibling = self.root / "build1"
        sibling.mkdir()
        cfg = self._cfg([literal])

        lines = stages.describe_stage("clean", cfg, 1)
        self.assertEqual(["clean: build[1]"], lines)

        ok, _out = self._clean(cfg)
        self.assertTrue(ok)
        self.assertFalse(os.path.lexists(str(literal)))
        self.assertTrue(sibling.is_dir())


if __name__ == "__main__":
    unittest.main()
