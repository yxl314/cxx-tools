# -*- coding: utf-8 -*-
"""``cxx_tools.common.pathmatch`` 的单元测试。"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from cxx_tools.common.pathmatch import ExcludeMatcher, expand_glob, has_glob
from tests.support.pkg.fake_host import fake_host


class TestHasGlob(unittest.TestCase):
    """glob 通配符判定。"""

    def test_detects_glob_characters(self):
        for pattern in ("*.cpp", "src/?", "build/[ab]", "a*b"):
            self.assertTrue(has_glob(pattern))
        for pattern in ("build", "src/generated", ".Help"):
            self.assertFalse(has_glob(pattern))


class TestExcludeMatcher(unittest.TestCase):
    """排除模式的路径匹配。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for rel in ("build/a.cpp", "src/build/b.cpp",
                    "src/gen/x.generated.cpp", "src/a.cpp"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("int x;\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _matched(self, patterns, component_names=False):
        matcher = ExcludeMatcher(
            self.root, patterns, component_names=component_names)
        relatives = ("build/a.cpp", "src/build/b.cpp",
                     "src/gen/x.generated.cpp", "src/a.cpp")
        return [rel for rel in relatives if matcher.matches(self.root / rel)]

    def test_plain_root_path_matches_only_root_level(self):
        self.assertEqual(self._matched(["build"]), ["build/a.cpp"])

    def test_plain_name_matches_any_component_when_enabled(self):
        self.assertEqual(
            self._matched(["build"], component_names=True),
            ["build/a.cpp", "src/build/b.cpp"])

    def test_trailing_slash_keeps_path_semantics(self):
        self.assertEqual(self._matched(["build/"]), ["build/a.cpp"])
        self.assertEqual(
            sorted(self._matched(["src/"])),
            ["src/a.cpp", "src/build/b.cpp", "src/gen/x.generated.cpp"])

    def test_glob_matches_file_name_at_any_level(self):
        self.assertEqual(
            self._matched(["*.generated.cpp"]), ["src/gen/x.generated.cpp"])

    def test_glob_matches_directory_prefix(self):
        self.assertEqual(self._matched(["build/*"]), ["build/a.cpp"])

    def test_glob_matches_ancestor_directory(self):
        self.assertEqual(
            self._matched(["*.generated.cpp"]), ["src/gen/x.generated.cpp"])

    def test_absolute_path_matches_subtree(self):
        self.assertEqual(
            self._matched([str(self.root / "src" / "build")]),
            ["src/build/b.cpp"])

    def test_relative_path_is_resolved_against_root(self):
        matcher = ExcludeMatcher(self.root, ["build"])
        self.assertTrue(matcher.matches("build/a.cpp"))
        self.assertFalse(matcher.matches("src/a.cpp"))

    def test_absolute_glob_matches_and_expands(self):
        pattern = str(self.root / "build" / "*.cpp")
        matcher = ExcludeMatcher(self.root, [pattern])
        self.assertTrue(matcher.matches(self.root / "build" / "a.cpp"))
        self.assertEqual(matcher.expand(),
                         [str(self.root / "build" / "a.cpp")])

    def test_expand_returns_literal_and_glob_matches(self):
        matcher = ExcludeMatcher(self.root, ["src/gen", "build/*"])
        expanded = {os.path.relpath(path, str(self.root)).replace(
                        os.sep, "/")
                    for path in matcher.expand()}
        self.assertEqual(expanded, {"src/gen", "build/a.cpp"})

    def test_expand_keeps_missing_literal_but_skips_empty_glob(self):
        matcher = ExcludeMatcher(self.root, ["src/missing", "src/*.nope"])
        expanded = [os.path.relpath(path, str(self.root)).replace(
                        os.sep, "/") for path in matcher.expand()]
        self.assertEqual(expanded, ["src/missing"])

    def test_case_folding_simulates_windows(self):
        with fake_host(True):
            self.assertEqual(self._matched(["BUILD"]), ["build/a.cpp"])

    def test_case_sensitive_matching_keeps_other_case(self):
        if os.name == "nt":
            self.skipTest("Windows 文件系统大小写不敏感")
        self.assertEqual(self._matched(["BUILD"]), [])

    def test_dot_relative_patterns_are_normalized(self):
        """``./build``、``src/./gen``、``src//gen`` 与裸路径写法等价（回归）。"""
        self.assertEqual(self._matched(["./build"]), ["build/a.cpp"])
        self.assertEqual(self._matched(["src/./gen"]),
                         ["src/gen/x.generated.cpp"])
        self.assertEqual(self._matched(["src//gen"]),
                         ["src/gen/x.generated.cpp"])

    def test_dot_relative_pattern_keeps_path_semantics(self):
        """``./build`` 归一化后仍按路径匹配，不退化成任意层级同名目录。"""
        self.assertEqual(self._matched(["./build"]), ["build/a.cpp"])

    def test_leading_slash_pattern_is_root_anchored(self):
        """项目根外的前导 ``/`` 按根锚定解释：``/build`` 等价 ``build``。"""
        self.assertEqual(self._matched(["/build"]), ["build/a.cpp"])
        self.assertEqual(self._matched(["/src//gen"]),
                         ["src/gen/x.generated.cpp"])

    def test_expand_and_matches_agree_on_normalized_patterns(self):
        """``expand`` 与 ``matches`` 对同一归一化模式给出同一组路径。"""
        matcher = ExcludeMatcher(self.root, ["./build", "src/./gen", "/src"])
        expanded = {os.path.relpath(path, str(self.root)).replace(os.sep, "/")
                    for path in matcher.expand()}
        self.assertEqual(expanded, {"build", "src", "src/gen"})
        for relative in ("build/a.cpp", "src/gen/x.generated.cpp",
                         "src/a.cpp"):
            self.assertTrue(matcher.matches(self.root / relative))

    def _external_dir(self, name="external"):
        """在项目根外创建真实目录并登记清理。

        Args:
            name (str): 目录名后缀，避免同用例内碰撞。

        Returns:
            Path: 项目根外的真实目录。
        """
        external = self.root.parent / (self.root.name + "-" + name)
        external.mkdir()
        self.addCleanup(shutil.rmtree, str(external), ignore_errors=True)
        return external

    def test_existing_external_absolute_pattern_keeps_absolute_semantics(self):
        """项目根外真实存在的绝对路径按绝对语义匹配，expand 不伪造根内路径。"""
        external = self._external_dir()
        (external / "a.cpp").write_text("int a;\n", encoding="utf-8")
        matcher = ExcludeMatcher(self.root, [str(external)])
        self.assertTrue(matcher.matches(external / "a.cpp"))
        self.assertFalse(matcher.matches(self.root / "build" / "a.cpp"))
        self.assertEqual([str(external)], matcher.expand())

    def test_existing_external_absolute_glob_keeps_absolute_semantics(self):
        """项目根外能展开出路径的绝对 glob 同样保持绝对语义。"""
        external = self._external_dir("glob")
        matched = external / "b.cpp"
        matched.write_text("int b;\n", encoding="utf-8")
        pattern = str(external / "*.cpp")
        matcher = ExcludeMatcher(self.root, [pattern])
        self.assertTrue(matcher.matches(matched))
        self.assertEqual([str(matched)], matcher.expand())


class TestExpandGlob(unittest.TestCase):
    """独立 glob 展开。"""

    def test_expand_glob_returns_sorted_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("b.cpp", "a.cpp"):
                (root / name).write_text("int x;\n", encoding="utf-8")
            self.assertEqual(
                expand_glob(str(root / "*.cpp")),
                [str(root / "a.cpp"), str(root / "b.cpp")])


if __name__ == "__main__":
    unittest.main()
