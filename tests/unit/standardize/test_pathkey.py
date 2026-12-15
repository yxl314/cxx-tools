# -*- coding: utf-8 -*-
"""文件身份去重键（pathkey）与大小写不敏感文件系统的去重行为。

APFS/HFS+（macOS 默认）与 NTFS（Windows）大小写不敏感：同一文件可以带不同
大小写拼写访问。``os.path.realpath`` 在这些平台上不保证把拼写规范成磁盘上的
大小写，``os.path.normcase`` 又只在 Windows 折叠大小写，因此旧的"路径键"
去重会把同一文件当成两个：重复处理、diff/staging 两条、``--apply`` 写两次。

这里统一用 ``(st_dev, st_ino)`` 身份键（取不到 inode 时退回路径键），并用
硬链接/mock 构造"同一文件的两个拼写"场景（Linux 上 ``os.link`` 的两个名字
共享 inode，与大小写不敏感文件系统上两个拼写指向同一文件等价）。
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.common.pathmatch import ExcludeMatcher
from cxx_tools.common.process import CommandResult
from cxx_tools.standardize import cli, discover, pathkey
from cxx_tools.standardize.rename import edits, scope, verify


class PathKeyTestCase(unittest.TestCase):
    """临时项目根与硬链接/大小写变体路径构造。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, text="int x;\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _hardlink(self, source, name):
        """返回同一文件的另一个名字。

        大小写不敏感文件系统（Windows/macOS 默认）上只建文件系统就能用另一个
        拼写访问同一文件：``os.path.samefile`` 直接为 True，无需真正建链接。
        POSIX 大小写敏感文件系统（Linux）上用硬链接模拟"同一文件两个名字"。
        """
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if (os.path.exists(str(target))
                    and os.path.samefile(str(source), str(target))):
                return target
        except OSError:
            pass
        try:
            os.link(str(source), str(target))
        except OSError as exc:  # pragma: no cover - 平台/文件系统限制
            self.skipTest("文件系统不支持硬链接: {0}".format(exc))
        return target


class TestFileKey(PathKeyTestCase):
    """身份键：同一文件不同拼写同键，不同文件不同键。"""

    def test_same_inode_spellings_share_key(self):
        source = self._write("src/a.cpp")
        alias = self._hardlink(source, "src/A.cpp")
        self.assertTrue(os.path.samefile(str(source), str(alias)))
        self.assertEqual(pathkey.file_key(str(source)),
                         pathkey.file_key(str(alias)))
        self.assertTrue(pathkey.same_file(str(source), str(alias)))

    def test_distinct_case_variant_files_keep_distinct_keys(self):
        lower = self._write("src/a.cpp")
        upper = self.root / "src" / "A.cpp"
        try:
            upper.write_text("int y;\n", encoding="utf-8")
        except OSError:  # pragma: no cover - 大小写不敏感文件系统
            self.skipTest("文件系统大小写不敏感，无法创建两个真实文件")
        if os.path.samefile(str(lower), str(upper)):  # pragma: no cover
            self.skipTest("文件系统大小写不敏感")
        self.assertNotEqual(pathkey.file_key(str(lower)),
                            pathkey.file_key(str(upper)))
        self.assertFalse(pathkey.same_file(str(lower), str(upper)))

    def test_mocked_case_insensitive_fs_dedupes_spellings(self):
        """模拟 APFS：两个拼写 stat 到同一个 (dev, ino)。"""
        target = self._write("src/a.cpp")
        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            try:
                name = os.path.basename(os.fspath(path)).lower()
            except (TypeError, ValueError):
                return real_stat(path, *args, **kwargs)
            if name == "a.cpp":
                return real_stat(str(target))
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(pathkey.os, "stat", side_effect=fake_stat):
            self.assertEqual(
                pathkey.file_key(str(self.root / "src" / "a.cpp")),
                pathkey.file_key(str(self.root / "src" / "A.cpp")))

    def test_zero_inode_falls_back_to_path_key(self):
        """FAT/网络共享 st_ino==0 时不能把所有文件当同一个。"""
        fake_info = mock.Mock(st_dev=7, st_ino=0)
        with mock.patch.object(pathkey.os, "stat", return_value=fake_info):
            key = pathkey.file_key(str(self.root / "missing.cpp"))
        self.assertEqual(key[0], "path")
        # 降级路径键带 normcase：Windows 上会小写化，不能拿原始大小写做
        # 子串断言。用同一套归一规则比较。
        self.assertIn(os.path.normcase(str(self.root / "missing.cpp")),
                      key[1])

    def test_missing_path_key_is_stable(self):
        first = pathkey.file_key(str(self.root / "x.cpp"))
        second = pathkey.file_key(str(self.root / "x.cpp"))
        self.assertEqual(first, second)
        self.assertNotEqual(
            first, pathkey.file_key(str(self.root / "y.cpp")))


class TestDiscoverIdentity(PathKeyTestCase):
    """源文件发现按文件身份去重。"""

    def _cfg(self, paths):
        return {
            "root": str(self.root),
            "paths": paths,
            "exclude": [],
            "build_dir": str(self.root / "build"),
            "stage_dir": str(self.root / ".standardize"),
        }

    def test_same_file_two_spellings_discovered_once(self):
        source = self._write("src/a.cpp")
        alias = self._hardlink(source, "src/A.cpp")
        files = discover.discover_files(
            self._cfg([str(source), str(alias)]))
        self.assertEqual(files, [str(source)])

    def test_distinct_case_variant_files_are_not_merged(self):
        self._write("src/a.cpp", "int a;\n")
        upper = self.root / "src" / "A.cpp"
        try:
            upper.write_text("int b;\n", encoding="utf-8")
        except OSError:  # pragma: no cover - 大小写不敏感文件系统
            self.skipTest("文件系统大小写不敏感")
        if os.path.samefile(str(self.root / "src" / "a.cpp"), str(upper)):
            self.skipTest("文件系统大小写不敏感")
        files = discover.discover_files(
            self._cfg([str(self.root / "src")]))
        self.assertEqual(
            sorted(os.path.basename(path) for path in files),
            ["A.cpp", "a.cpp"])


class TestCliRealKey(PathKeyTestCase):
    """cli 的 tidy 导出/暂存键按文件身份去重。"""

    def test_real_key_dedupes_same_file_spellings(self):
        source = self._write("src/a.cpp")
        alias = self._hardlink(source, "src/A.cpp")
        self.assertEqual(cli._real_key(str(source)),
                         cli._real_key(str(alias)))

    def test_real_key_keeps_distinct_files_apart(self):
        first = self._write("src/a.cpp")
        second = self._write("src/b.cpp")
        self.assertNotEqual(cli._real_key(str(first)),
                            cli._real_key(str(second)))


class TestScopeIdentity(PathKeyTestCase):
    """改名作用域按文件身份判定，大小写变体拼写不算越界。"""

    def _compile_db(self):
        database = self.root / "build"
        database.mkdir(parents=True, exist_ok=True)
        (database / "compile_commands.json").write_text(
            json.dumps([{
                "directory": str(database),
                "file": str(self.root / "src" / "main.cpp"),
                "arguments": ["g++", "-I" + str(self.root / "inc"),
                              "-c", str(self.root / "src" / "main.cpp")],
            }]), encoding="utf-8")
        return database

    def _scope_with_alias_include(self):
        header = self._write("inc/util.h", "int value;\n")
        alias = self._hardlink(header, "inc/Util.h")
        source = self._write(
            "src/main.cpp",
            '#include "Util.h"\nint main() { return 0; }\n')
        database = self._compile_db()
        cfg = {
            "root": str(self.root),
            "paths": [str(self.root)],
            "exclude": [],
            "build_dir": str(database),
            "stage_dir": str(self.root / ".standardize"),
        }
        built = scope.build_scope(cfg, [str(source), str(header)],
                                  str(database))
        return built, header, alias

    def test_contains_accepts_case_variant_spelling(self):
        built, header, alias = self._scope_with_alias_include()
        other = self._write("inc/other.h", "int other;\n")
        self.assertTrue(built.contains(str(header)))
        self.assertTrue(built.contains(str(alias)))
        self.assertFalse(built.contains(str(other)))

    def test_case_variant_include_is_not_reported_uncovered(self):
        built, _header, _alias = self._scope_with_alias_include()
        self.assertEqual(built.uncovered, [])

    def test_build_plan_allows_case_variant_fix_path(self):
        built, header, alias = self._scope_with_alias_include()
        content = header.read_text(encoding="utf-8")
        from cxx_tools.standardize.rename import export
        fix = export.RawFix(
            "member", str(alias), content.index("value"), len("value"),
            "__cxx_rn_Member_value", "tu", 0)
        plan = edits.build_plan(
            [fix], built, lambda path: Path(path).read_bytes(),
            [("Member", "", "t_")])
        self.assertEqual(plan.outside, 0)
        self.assertEqual(plan.total, 1)
        self.assertEqual(len(plan.edits), 1)

    def test_compile_db_case_variant_tu_is_matched(self):
        """编译数据库的 file 拼写只有大小写不同时也要认成同一个 TU。"""
        header = self._write("inc/util.h", "int value;\n")
        alias = self._hardlink(header, "inc/Util.h")
        source = self._write(
            "src/main.cpp",
            '#include "util.h"\nint main() { return 0; }\n')
        database = self.root / "build"
        database.mkdir(parents=True, exist_ok=True)
        (database / "compile_commands.json").write_text(
            json.dumps([{
                "directory": str(database),
                "file": str(alias),
                "arguments": ["g++", "-I" + str(self.root / "inc"),
                              "-c", str(alias)],
            }]), encoding="utf-8")
        cfg = {
            "root": str(self.root),
            "paths": [str(self.root)],
            "exclude": [],
            "build_dir": str(database),
            "stage_dir": str(self.root / ".standardize"),
        }
        built = scope.build_scope(cfg, [str(source), str(header)],
                                  str(database))
        self.assertEqual(built.tus, [str(header)])

    def test_detect_accepts_case_variant_warning(self):
        built, _header, alias = self._scope_with_alias_include()
        warning = (
            "{0}:1:5: warning: invalid case style for member 'value' "
            "[readability-identifier-naming]").format(alias)
        result = CommandResult([], 0, warning, "", 0.0)
        with mock.patch.object(verify, "run_command", return_value=result):
            violations = verify.detect(built, "tidy", "db")
        self.assertEqual(len(violations), 1)


if __name__ == "__main__":
    unittest.main()
