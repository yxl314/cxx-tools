# -*- coding: utf-8 -*-
"""common/paths 的单元测试。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest import mock


from cxx_tools.common import paths
from cxx_tools.common.errors import ConfigError
from cxx_tools.common.paths import (
    display_path, ensure_dir, find_executable, is_absolute_path)
from tests.support.common import TempRootCase
from tests.support.pkg.platform import posix_only


class TestPaths(unittest.TestCase):
    """路径解析与边界判断的对外行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_resolve_relative_value_joins_base(self):
        self.assertEqual(paths.resolve(str(self.root), "a/b"),
                         str(self.root / "a" / "b"))

    def test_is_within_rejects_outside_path(self):
        self.assertTrue(paths.is_within(str(self.root), str(self.root / "a")))
        self.assertFalse(paths.is_within(str(self.root), str(self.root.parent)))

    def test_same_path_normalizes_dot_segments(self):
        self.assertTrue(paths.same_path(str(self.root), str(self.root / ".")))
        self.assertFalse(paths.same_path(str(self.root), str(self.root / "x")))

    def test_is_within_returns_false_on_relative_path_error(self):
        from unittest import mock
        with mock.patch("cxx_tools.common.paths.os.path.relpath",
                        side_effect=ValueError("different drive")):
            self.assertFalse(paths.is_within(str(self.root), str(self.root / "a")))

    def test_is_within_returns_false_for_absolute_relative_path(self):
        # 防御式语义：relpath 返回的"相对路径"若以分隔符开头（Windows 上
        # Python 3.13+ 的 ntpath.isabs 不再把 \foo 当绝对路径），必须按
        # 越界处理为 False，不能混用绝对/相对语义。
        import os
        from unittest import mock
        with mock.patch("cxx_tools.common.paths.os.path.relpath",
                        return_value=os.path.sep + "absolute"):
            self.assertFalse(paths.is_within(str(self.root), str(self.root / "a")))

    def test_is_absolute_path_matches_platform_absolute_semantics(self):
        import os
        self.assertTrue(paths.is_absolute_path(os.path.abspath("x")))
        self.assertFalse(paths.is_absolute_path("x"))
        self.assertFalse(paths.is_absolute_path(""))
        if os.name == "nt":
            # Python 3.13 起 ntpath.isabs("\\foo")/("/foo") 为 False，但
            # rooted path 的实际语义仍是绝对路径。
            self.assertTrue(paths.is_absolute_path("\\rooted"))
            self.assertTrue(paths.is_absolute_path("/rooted"))
        else:
            # POSIX 上反斜杠是合法文件名字符，不能当绝对路径。
            self.assertFalse(paths.is_absolute_path("\\rooted"))
            self.assertTrue(paths.is_absolute_path("/rooted"))

    def test_is_within_real_reports_nul_as_config_error(self):
        """含 NUL 的路径（TOML ``\\u0000``）：realpath 的 ValueError 必须收敛
        成 ConfigError（配置错误退出 2），不能以 traceback 收场（V3 回归）。"""
        assert_inside = paths.is_within_real(
            str(self.root), str(self.root / "inside"))
        self.assertTrue(assert_inside)
        with self.assertRaises(ConfigError) as caught:
            paths.is_within_real(str(self.root), str(self.root) + "/a\u0000b")
        self.assertIn("not a valid path", str(caught.exception))

    def test_is_within_real_returns_false_on_oserror(self):
        """realpath 抛 OSError 时保持原语义：保守返回 False。"""
        with mock.patch.object(paths, "safe_realpath",
                               side_effect=OSError("denied")):
            self.assertFalse(paths.is_within_real("/a", "/a/b"))


class TestPathHelpers(TempRootCase):
    """目录创建、路径展示与可执行文件定位。"""

    def _write_executable(self, path):
        """写一个带可执行位的假文件并返回 resolve 后的路径。

        Args:
            path (Path): 目标路径。

        Returns:
            Path: resolve 后的可执行文件路径。
        """
        path.write_text("fake\n", encoding="utf-8")
        path.chmod(0o755)
        return path.resolve()

    def test_ensure_dir_creates_nested_directory(self):
        target = self.root / "a" / "b"
        self.assertEqual(ensure_dir(target), target)
        self.assertTrue(target.is_dir())

    def test_ensure_dir_on_existing_directory_is_noop(self):
        ensure_dir(self.root)
        self.assertTrue(self.root.is_dir())

    def test_ensure_dir_empty_path_is_noop(self):
        # 空路径解析为当前目录；不创建也不报错。
        ensure_dir("")

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: POSIX 的 os.path.isabs 语义")
    def test_is_absolute_path_posix_semantics(self):
        self.assertTrue(is_absolute_path("/tmp/x"))
        self.assertFalse(is_absolute_path("relative/x"))
        self.assertFalse(is_absolute_path("C:/x"))

    def test_is_absolute_path_windows_rooted_path(self):
        # CPython 3.13+ 的 ntpath.isabs 对 rooted path 返回 False；helper 要
        # 保持"UNIX 风格绝对路径 + Windows 根路径都算绝对"的语义。
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True):
            self.assertTrue(is_absolute_path("/opt/x"))
            self.assertTrue(is_absolute_path("\\tools\\clang"))
            self.assertTrue(is_absolute_path("C:/x"))
            self.assertTrue(is_absolute_path("C:\\x"))
            self.assertFalse(is_absolute_path("relative/x"))

    def test_display_path_inside_root_returns_relative(self):
        # Windows 的分隔符是反斜杠，用 Path 比较而不是字面量字符串。
        self.assertEqual(
            Path(display_path(self.root / "src" / "a.cpp", self.root)),
            Path("src") / "a.cpp")

    def test_display_path_outside_root_returns_original(self):
        outside = self.root / "outside.txt"
        self.assertEqual(display_path(outside, self.root / "root"),
                         str(outside))

    def test_find_executable_plain_target_returns_file(self):
        executable = self._write_executable(self.root / "demo")
        self.assertEqual(find_executable(self.root, "demo"), executable)

    def test_find_executable_windows_branch_adds_exe_suffix(self):
        exe = self._write_executable(self.root / "demo.exe")
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True):
            self.assertEqual(find_executable(self.root, "demo"), exe)

    def test_find_executable_target_already_suffixed_is_not_doubled(self):
        exe = self._write_executable(self.root / "demo.exe")
        with mock.patch("cxx_tools.common.host.is_windows", return_value=True):
            self.assertEqual(find_executable(self.root, "demo.exe"), exe)
        self.assertFalse((self.root / "demo.exe.exe").exists())

    def test_find_executable_searches_bin_subdirectory(self):
        (self.root / "bin").mkdir()
        exe = self._write_executable(self.root / "bin" / "demo")
        self.assertEqual(find_executable(self.root, "demo"), exe)

    def test_find_executable_missing_target_returns_none(self):
        self.assertIsNone(find_executable(self.root, "demo"))

    def test_find_executable_empty_target_returns_none(self):
        self.assertIsNone(find_executable(self.root, ""))

    def test_find_executable_rglob_fallback_finds_nested_path(self):
        (self.root / "nested").mkdir()
        exe = self._write_executable(self.root / "nested" / "demo")
        self.assertEqual(find_executable(self.root, "demo"), exe)

    def test_find_executable_target_with_glob_chars_is_literal(self):
        """target 里的 ``[]`` 是字面文件名，不能按 glob 展开（回归）。"""
        decoy = self._write_executable(self.root / "demo1")
        self.assertIsNone(find_executable(self.root, "demo[1]"))
        (self.root / "nested").mkdir()
        literal = self._write_executable(self.root / "nested" / "demo[1]")
        self.assertEqual(find_executable(self.root, "demo[1]"), literal)
        self.assertNotEqual(find_executable(self.root, "demo[1]"), decoy)


class TestCaseInsensitiveDetection(unittest.TestCase):
    """文件系统大小写语义探测（macOS 默认 APFS 不敏感、Linux ext4 敏感）。"""

    def setUp(self):
        paths._CASE_INSENSITIVE_CACHE.clear()
        self.addCleanup(paths._CASE_INSENSITIVE_CACHE.clear)

    def test_same_path_folds_case_on_insensitive_filesystem(self):
        """探测为不敏感时，仅大小写不同的路径视为同一路径。"""
        with mock.patch.object(paths, "_probe_case_insensitive",
                               return_value=True):
            self.assertTrue(paths.same_path("/tmp/A/B", "/tmp/a/b"))
            self.assertTrue(paths.same_path("/tmp/a/b", "/tmp/A/B"))

    def test_same_path_keeps_case_on_sensitive_filesystem(self):
        """探测为敏感时保持严格区分（Linux ext4 行为不变）。"""
        if os.name == "nt":
            self.skipTest("Windows 文件系统恒为大小写不敏感")
        with mock.patch.object(paths, "_probe_case_insensitive",
                               return_value=False):
            self.assertFalse(paths.same_path("/tmp/A/B", "/tmp/a/b"))
            self.assertTrue(paths.same_path("/tmp/a/b", "/tmp/a/b"))

    def test_probe_failure_is_conservative(self):
        """探测抛异常时保守视为敏感，不能影响路径判断。"""
        if os.name == "nt":
            self.skipTest("Windows 文件系统恒为大小写不敏感")
        with mock.patch.object(paths, "_probe_case_insensitive",
                               side_effect=OSError("denied")):
            self.assertFalse(paths.same_path("/tmp/A/B", "/tmp/a/b"))

    def test_detection_is_cached_per_directory(self):
        """同一目录只探测一次（matches 对每个文件都会查大小写语义）。"""
        if os.name == "nt":
            self.skipTest("Windows 走常量分支，不做探测")
        with mock.patch.object(paths, "_probe_case_insensitive",
                               return_value=True) as probe:
            self.assertTrue(paths.is_case_insensitive(tempfile.gettempdir()))
            self.assertTrue(paths.is_case_insensitive(tempfile.gettempdir()))
        self.assertEqual(1, probe.call_count)

    def test_windows_is_always_case_insensitive(self):
        """Windows 恒为不敏感，不做临时文件探测。"""
        with mock.patch.object(paths.host, "is_windows", return_value=True), \
                mock.patch.object(paths, "_probe_case_insensitive") as probe:
            self.assertTrue(paths.is_case_insensitive("/anything"))
        probe.assert_not_called()

    def test_real_probe_matches_platform_filesystem(self):
        """真实探测：macOS 默认不敏感，Linux 敏感。"""
        if os.name == "nt":
            self.skipTest("Windows 走常量分支，不做探测")
        with tempfile.TemporaryDirectory() as tmp:
            probed = paths._probe_case_insensitive(tmp)
        self.assertIsInstance(probed, bool)
        if sys.platform == "darwin":
            self.assertTrue(probed)
        else:
            self.assertFalse(probed)

    @posix_only("只读目录探测是 POSIX 语义")
    def test_probe_works_in_read_only_directory(self):
        """只读目录不再因为无法创建探测文件而被误判成大小写敏感（S6）。

        旧实现用 ``tempfile.mkstemp`` 往目录里写文件：``/System``、只读挂载、
        只读源码树上创建失败 → 返回 None → 保守按敏感处理，APFS 被漏判。
        """
        tmp = tempfile.mkdtemp(prefix="cxx-case-probe-")
        self.addCleanup(__import__("shutil").rmtree, tmp, ignore_errors=True)
        try:
            os.chmod(tmp, 0o555)
            probed = paths._probe_case_insensitive(tmp)
        finally:
            os.chmod(tmp, 0o755)
        self.assertIsInstance(probed, bool)
        if sys.platform == "darwin":
            self.assertTrue(probed)
        else:
            self.assertFalse(probed)

    @posix_only("探测不应写任何文件")
    def test_probe_does_not_create_files(self):
        """大小写探测不得在目标目录里创建/删除任何文件（V13 回归）。

        旧实现会创建 ``.CxxCaseProbe-*.tmp``；``--check-config``/``--dry-run``
        声称只读，不能在用户项目根留下文件系统事件。这里直接禁掉
        ``tempfile.mkstemp`` 并要求探测仍然给出确定结果。
        """
        with tempfile.TemporaryDirectory() as tmp:
            before = sorted(os.listdir(tmp))
            with mock.patch(
                    "tempfile.mkstemp",
                    side_effect=AssertionError("must not create probe files")):
                probed = paths._probe_case_insensitive(tmp)
            self.assertEqual(before, sorted(os.listdir(tmp)))
        self.assertIsInstance(probed, bool)

    def test_probe_returns_none_for_illegal_directory(self):
        """含 NUL 的目录路径无法探测：保守返回 None，不抛异常。"""
        self.assertIsNone(paths._probe_case_insensitive("/tmp/a\u0000b"))


class TestPathKey(unittest.TestCase):
    """path_key：绝对化 + 按文件系统大小写语义折叠（S1 回归）。

    ``ci clean`` 的日志目录保留（``path_key(child) == path_key(keep)``）、clean
    去重，以及 audit/compile_db 的重复诊断都用 ``path_key`` 做集合键；macOS
    APFS 默认大小写不敏感，拼写不同必须得到同一个键，否则会误删保留目录 /
    重复计入。
    """

    def setUp(self):
        paths._CASE_INSENSITIVE_CACHE.clear()
        self.addCleanup(paths._CASE_INSENSITIVE_CACHE.clear)

    def test_folds_case_on_insensitive_filesystem(self):
        """探测为不敏感时（APFS）大小写拼写得到同一个键。"""
        with mock.patch.object(paths, "_probe_case_insensitive",
                               return_value=True):
            self.assertEqual(paths.path_key("/tmp/Logs"),
                             paths.path_key("/tmp/logs"))
            self.assertEqual(paths.path_key("/tmp/Logs/A.TXT"),
                             paths.path_key("/tmp/logs/a.txt"))

    def test_keeps_case_on_sensitive_filesystem(self):
        """探测为敏感时（Linux ext4）保持严格区分。"""
        if os.name == "nt":
            self.skipTest("Windows 文件系统恒为大小写不敏感")
        with mock.patch.object(paths, "_probe_case_insensitive",
                               return_value=False):
            self.assertNotEqual(paths.path_key("/tmp/Logs"),
                                paths.path_key("/tmp/logs"))

    def test_real_filesystem_folds_only_when_probe_says_insensitive(self):
        """真实文件系统上 path_key 与 is_case_insensitive 同一口径。"""
        if os.name == "nt":
            self.assertEqual(paths.path_key("C:/Proj/Logs"),
                             paths.path_key("c:/proj/logs"))
            return
        with tempfile.TemporaryDirectory() as tmp:
            insensitive = paths.is_case_insensitive(tmp)
            left = paths.path_key(os.path.join(tmp, "Logs"))
            right = paths.path_key(os.path.join(tmp, "logs"))
        self.assertEqual(insensitive, left == right)

    def test_fold_is_ascii_only_like_apfs(self):
        """APFS 的简单折叠不会把 ``ß`` 与 ``ss`` 当成同一文件。

        完整 ``str.casefold()`` 会把 ``ß`` 折成 ``ss``（``ﬃ`` → ``ffi``），
        那是本地化排序而不是文件系统语义；去重键若用完整 casefold 会把磁盘
        上两个不同文件合并成一个。
        """
        with mock.patch.object(paths, "_probe_case_insensitive",
                               return_value=True):
            self.assertNotEqual(paths.path_key("/tmp/ß"),
                                paths.path_key("/tmp/ss"))
            # 非 ASCII 字母原样保留，仅 ASCII 字母折叠。
            self.assertEqual(paths.path_key("/tmp/Straße.txt"),
                             paths.path_key("/tmp/straße.txt"))


class TestExtendPath(unittest.TestCase):
    r"""Windows 长路径 ``\\?\`` 前缀（纯函数，nt 路径语义）。"""

    def _extend(self, value):
        """按 Windows 语义调用 extend_path。"""
        with mock.patch.object(paths.host, "is_windows", return_value=True):
            return paths.extend_path(value)

    def test_drive_absolute_path_gets_prefix(self):
        self.assertEqual("\\\\?\\C:\\proj\\a",
                         self._extend("C:\\proj\\a"))
        # 配置里常见的正斜杠写法先统一成反斜杠再加前缀。
        self.assertEqual("\\\\?\\C:\\proj\\a",
                         self._extend("C:/proj/a"))

    def test_unc_path_uses_unc_prefix(self):
        self.assertEqual("\\\\?\\UNC\\server\\share\\x",
                         self._extend("\\\\server\\share\\x"))

    def test_already_extended_path_is_unchanged(self):
        for value in ("\\\\?\\C:\\x",
                      "\\\\?\\UNC\\server\\share"):
            self.assertEqual(value, self._extend(value))

    def test_relative_and_rooted_paths_are_unchanged(self):
        self.assertEqual("a\\b", self._extend("a\\b"))
        self.assertEqual("\\foo", self._extend("\\foo"))

    def test_posix_path_is_unchanged(self):
        with mock.patch.object(paths.host, "is_windows", return_value=False):
            self.assertEqual("/tmp/x", paths.extend_path("/tmp/x"))


if __name__ == "__main__":
    unittest.main()
