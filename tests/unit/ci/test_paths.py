# -*- coding: utf-8 -*-
"""ci/paths 的单元测试。"""

from pathlib import Path
import os
import tempfile
import unittest


from cxx_tools.ci import paths
from cxx_tools.common.errors import ConfigError


class TestUncPath(unittest.TestCase):
    """CI3-11：只把 ``\\server\\share`` 形态判为 UNC，扩展/设备前缀不误报。"""

    def test_real_unc_paths_are_detected(self):
        for value in (r"\\server\share", r"\\server\share\proj",
                      r"\\localhost\C$\proj", "//server/share",
                      "//server/share/proj"):
            with self.subTest(value=value):
                self.assertTrue(paths.is_unc_path(value))

    def test_extended_length_prefix_is_not_unc(self):
        # ``\\?\C:\...`` 是合法长路径写法，不能提示 net use。
        for value in (r"\\?\C:\very\long\path", "//?/C:/very/long",
                      r"\\?\UNC\server\share"):
            with self.subTest(value=value):
                self.assertFalse(paths.is_unc_path(value))

    def test_device_prefix_is_not_unc(self):
        for value in (r"\\.\C:", r"\\.\pipe\name", "//./C:"):
            with self.subTest(value=value):
                self.assertFalse(paths.is_unc_path(value))

    def test_incomplete_or_relative_paths_are_not_unc(self):
        for value in (r"\\server", "//server", "", None, "/tmp/x",
                      "C:/local", "relative/path"):
            with self.subTest(value=value):
                self.assertFalse(paths.is_unc_path(value))


class TestPaths(unittest.TestCase):
    """clean 目标边界检查：错误路径必须在删除前被拒绝。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "build").mkdir()
        (self.root / "src").mkdir()
        (self.root / ".git").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _paths(self, sources=None, allowed=None):
        return ([str(item) for item in (sources or [self.root / "src"])],
                [str(item) for item in (allowed or [])])

    def _patterns(self, raw, sources=None, allowed=None):
        source_dirs, allowed_dirs = self._paths(sources, allowed)
        return paths.resolve_clean_patterns(
            raw, str(self.root), source_dirs, allowed_dirs)

    def _expand(self, patterns, sources=None, allowed=None):
        source_dirs, allowed_dirs = self._paths(sources, allowed)
        return paths.expand_clean_targets(
            patterns, str(self.root), source_dirs, allowed_dirs)

    def test_resolve_clean_patterns_allows_build_dir(self):
        build = str(self.root / "build")
        self.assertEqual(self._patterns([build]), [build])

    def test_resolve_clean_patterns_rejects_root(self):
        with self.assertRaises(ConfigError):
            self._patterns([str(self.root)])

    def test_resolve_clean_patterns_rejects_outside_path(self):
        with self.assertRaises(ConfigError):
            self._patterns([str(self.root.parent)])

    def test_resolve_clean_patterns_rejects_git_metadata(self):
        with self.assertRaises(ConfigError):
            self._patterns([str(self.root / ".git")])

    def test_resolve_clean_patterns_rejects_source_child(self):
        source = self.root / "src"
        (source / "main.cpp").write_text("int main() {}\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._patterns([str(source / "main.cpp")])

    def test_resolve_clean_patterns_rejects_source_dir_parent(self):
        app = self.root / "app"
        (app / "tests").mkdir(parents=True)
        with self.assertRaises(ConfigError):
            self._patterns([str(app)], sources=[app / "tests"])

    def test_resolve_clean_patterns_rejects_parent_of_allowed_build(self):
        source = self.root / "src"
        build = source / "build"
        build.mkdir()
        with self.assertRaises(ConfigError):
            self._patterns([str(source)], sources=[source], allowed=[build])

    def test_resolve_clean_patterns_rejects_outside_unmatched_glob(self):
        with self.assertRaises(ConfigError):
            self._patterns(["../does-not-exist/*"])

    def test_resolve_clean_patterns_prefers_existing_literal_path(self):
        literal = self.root / "build[1]"
        other = self.root / "build1"
        literal.mkdir()
        other.mkdir()
        self.assertEqual(self._patterns([str(literal)]), [str(literal)])
        self.assertTrue(other.is_dir())

    def test_resolve_clean_patterns_rejects_empty_entry(self):
        with self.assertRaises(ConfigError):
            self._patterns([""])

    def test_resolve_clean_patterns_keeps_glob_unexpanded(self):
        """加载期只校验模式：glob 不冻结成当前匹配列表（CI-2）。"""
        (self.root / "b1").mkdir()
        (self.root / "b2").mkdir()
        (self.root / "build").mkdir(exist_ok=True)
        pattern = str(self.root / "b*")
        self.assertEqual(self._patterns([pattern]), [pattern])

    def test_resolve_clean_patterns_deduplicates(self):
        target = str(self.root / "build")
        self.assertEqual(self._patterns([target, target]), [target])

    def test_expand_clean_targets_expands_glob_at_execution_time(self):
        (self.root / "b1").mkdir()
        (self.root / "b2").mkdir()
        pattern = str(self.root / "b*")
        self.assertEqual(
            self._expand([pattern]),
            sorted([str(self.root / "b1"), str(self.root / "b2"),
                    str(self.root / "build")]))

    def test_expand_clean_targets_sees_files_created_after_load(self):
        """门禁/构建在加载之后生成的文件也必须被清理（CI-2）。"""
        artifacts = self.root / "artifacts"
        artifacts.mkdir()
        pattern = str(artifacts / "*.log")
        self.assertEqual(self._patterns([pattern]), [pattern])
        self.assertEqual(self._expand([pattern]), [])
        generated = artifacts / "generated.log"
        generated.write_text("generated\n", encoding="utf-8")
        self.assertEqual(self._expand([pattern]), [str(generated)])

    def test_expand_clean_targets_drops_missing_literal(self):
        missing = str(self.root / "missing")
        self.assertEqual(self._patterns([missing]), [missing])
        self.assertEqual(self._expand([missing]), [])

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_expand_clean_targets_keeps_symlinks_with_same_realpath(self):
        """去重键不解析符号链接：两个链接是不同条目（CI-5）。"""
        target = self.root / "build"
        link_a = self.root / "linkA"
        link_b = self.root / "linkB"
        os.symlink(str(target), str(link_a))
        os.symlink(str(target), str(link_b))
        patterns = self._patterns([str(link_a), str(link_b)],
                                  allowed=[target])
        self.assertEqual(patterns, sorted([str(link_a), str(link_b)]))
        self.assertEqual(self._expand(patterns, allowed=[target]),
                         sorted([str(link_a), str(link_b)]))

    def test_expand_clean_targets_deduplicates_same_spelling(self):
        target = str(self.root / "build")
        self.assertEqual(self._expand([target, target]), [target])

    def test_resolve_clean_patterns_rejects_recursive_glob(self):
        """``**`` 在加载期报配置错误，不做静默单段降级。"""
        for pattern in ("**", "build/**", str(self.root / "build" / "**"),
                        str(self.root / "**" / "*.o")):
            with self.subTest(pattern=pattern):
                with self.assertRaises(ConfigError) as caught:
                    self._patterns([pattern])
                self.assertIn("**", str(caught.exception))

    def test_expand_clean_targets_rejects_recursive_glob(self):
        """执行期同样拒绝 ``**``（直接调用 expand 的 API 也不能静默降级）。"""
        with self.assertRaises(ConfigError) as caught:
            self._expand([str(self.root / "build" / "**")])
        self.assertIn("**", str(caught.exception))

    def test_expand_clean_targets_rejects_boundary_crossing_match(self):
        """加载后出现的越界匹配（符号链接指向源码）必须拒绝。"""
        if os.name == "nt":
            self.skipTest("平台不适用: Windows 创建符号链接需要额外权限")
        source = self.root / "src"
        (source / "main.cpp").write_text("int main() {}\n", encoding="utf-8")
        artifacts = self.root / "artifacts"
        artifacts.mkdir()
        os.symlink(str(source), str(artifacts / "evil"))
        with self.assertRaises(ConfigError):
            self._expand([str(artifacts / "evil")])


class TestNulPaths(unittest.TestCase):
    """clean/配置路径含 NUL 转 ConfigError（V3 回归），不以 traceback 收场。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        (self.root / "build").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_nul_clean_pattern_is_config_error(self):
        with self.assertRaises(ConfigError) as caught:
            paths.resolve_clean_patterns(
                ["a\u0000b"], str(self.root), [str(self.root / "src")], [])
        self.assertIn("not a valid path", str(caught.exception))

    def test_nul_source_dir_is_config_error(self):
        with self.assertRaises(ConfigError) as caught:
            paths.resolve_clean_patterns(
                [str(self.root / "build")], str(self.root),
                [str(self.root) + "/src\u0000bad"], [])
        self.assertIn("not a valid path", str(caught.exception))

    def test_nul_expand_target_is_config_error(self):
        with self.assertRaises(ConfigError) as caught:
            paths.expand_clean_targets(
                [str(self.root / "build") + "\u0000"], str(self.root), [], [])
        self.assertIn("not a valid path", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
