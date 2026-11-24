# -*- coding: utf-8 -*-
"""ci/paths 的单元测试。"""

from pathlib import Path
import tempfile
import unittest


from cxx_tools.ci import paths
from cxx_tools.common.errors import ConfigError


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

    def _clean(self, raw, sources=None, allowed=None):
        return paths.resolve_clean_targets(
            raw, str(self.root),
            [str(item) for item in (sources or [self.root / "src"])],
            [str(item) for item in (allowed or [])])

    def test_resolve_clean_targets_allows_build_dir(self):
        self.assertEqual(self._clean([str(self.root / "build")]),
                         [str(self.root / "build")])

    def test_resolve_clean_targets_rejects_project_root(self):
        with self.assertRaises(ConfigError):
            self._clean([str(self.root)])

    def test_resolve_clean_targets_rejects_outside_path(self):
        with self.assertRaises(ConfigError):
            self._clean([str(self.root.parent)])

    def test_resolve_clean_targets_rejects_git_metadata(self):
        with self.assertRaises(ConfigError):
            self._clean([str(self.root / ".git")])

    def test_resolve_clean_targets_rejects_source_child(self):
        source = self.root / "src"
        (source / "main.cpp").write_text("int main() {}\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._clean([str(source / "main.cpp")])

    def test_resolve_clean_targets_rejects_source_dir_parent(self):
        app = self.root / "app"
        (app / "tests").mkdir(parents=True)
        with self.assertRaises(ConfigError):
            self._clean([str(app)], sources=[app / "tests"])

    def test_resolve_clean_targets_rejects_parent_of_allowed_build(self):
        source = self.root / "src"
        build = source / "build"
        build.mkdir()
        with self.assertRaises(ConfigError):
            self._clean([str(source)], sources=[source], allowed=[build])

    def test_resolve_clean_targets_rejects_outside_unmatched_glob(self):
        with self.assertRaises(ConfigError):
            self._clean(["../does-not-exist/*"])

    def test_resolve_clean_targets_prefers_existing_literal_path(self):
        literal = self.root / "build[1]"
        other = self.root / "build1"
        literal.mkdir()
        other.mkdir()
        self.assertEqual(self._clean([str(literal)]), [str(literal)])
        self.assertTrue(other.is_dir())

    def test_resolve_clean_targets_rejects_empty_entry(self):
        with self.assertRaises(ConfigError):
            self._clean([""])

    def test_resolve_clean_targets_expands_glob(self):
        (self.root / "b1").mkdir()
        (self.root / "b2").mkdir()
        result = self._clean(["b*"])
        self.assertEqual(result, sorted([str(self.root / "b1"),
                                         str(self.root / "b2"),
                                         str(self.root / "build")]))

    def test_resolve_clean_targets_deduplicates(self):
        target = str(self.root / "build")
        self.assertEqual(self._clean([target, target]), [target])


if __name__ == "__main__":
    unittest.main()
