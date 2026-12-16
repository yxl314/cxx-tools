# -*- coding: utf-8 -*-
"""``cxx_tools.common.pathmatch`` 的单元测试。"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from unittest import mock

from cxx_tools.common import paths
from cxx_tools.common.pathmatch import ExcludeMatcher, expand_glob, has_glob
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.platform import posix_only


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
        paths._CASE_INSENSITIVE_CACHE.clear()
        self.addCleanup(paths._CASE_INSENSITIVE_CACHE.clear)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for rel in ("build/a.cpp", "src/build/b.cpp",
                    "src/gen/x.generated.cpp", "src/a.cpp",
                    "src/x.h", "src/inc/y.h", "src/a/gen/x.cpp"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("int x;\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _matched(self, patterns, component_names=False):
        matcher = ExcludeMatcher(
            self.root, patterns, component_names=component_names)
        relatives = ("build/a.cpp", "src/build/b.cpp",
                     "src/gen/x.generated.cpp", "src/a.cpp",
                     "src/x.h", "src/inc/y.h", "src/a/gen/x.cpp")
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
            ["src/a.cpp", "src/a/gen/x.cpp", "src/build/b.cpp",
             "src/gen/x.generated.cpp", "src/inc/y.h", "src/x.h"])

    def test_glob_matches_file_name_at_any_level(self):
        self.assertEqual(
            self._matched(["*.generated.cpp"]), ["src/gen/x.generated.cpp"])

    def test_glob_matches_directory_prefix(self):
        self.assertEqual(self._matched(["build/*"]), ["build/a.cpp"])

    def test_glob_matches_ancestor_directory(self):
        """R3C-7：祖先目录命中（此前与上一条用例重复、零覆盖）。

        模式 ``src/*/gen`` 只完整匹配 ``src/a/gen`` 这个祖先目录，路径本身
        ``src/a/gen/x.cpp`` 不在模式层级上；祖先匹配漏检（变异 PM3 把循环
        少跑一层）时该用例必须失败。
        """
        self.assertEqual(
            self._matched(["src/*/gen"]), ["src/a/gen/x.cpp"])

    def test_single_star_does_not_cross_directory_separator(self):
        """R3C-1：``matches`` 与 ``expand`` 同为 shell glob 语义。

        ``src/*.h`` 只命中 ``src`` 直下的头文件，不能命中 ``src/inc/y.h``；
        旧实现里 ``matches``（fnmatch，``*`` 跨 ``/``）返回 True 而
        ``expand``（glob，``*`` 不跨 ``/``）返回空列表，两套口径矛盾。
        """
        matcher = ExcludeMatcher(self.root, ["src/*.h"])
        self.assertTrue(matcher.matches(self.root / "src" / "x.h"))
        self.assertFalse(matcher.matches(self.root / "src" / "inc" / "y.h"))
        expanded = {self._relative(path) for path in matcher.expand()}
        self.assertEqual({"src/x.h"}, expanded)

    def test_matches_and_expand_agree_on_glob_patterns(self):
        """R3C-1：同一 glob 模式下 ``matches`` 命中集与 ``expand`` 展开集一致。

        对每个受测文件，``matches`` 为真当且仅当 ``expand`` 返回了该文件
        本身或它的某个祖先目录（展开集是“交给外部工具的清单”，matches 是
        内部过滤，两者必须表达同一集合）。
        """
        relatives = [
            "src/a.cpp", "src/x.h", "src/inc/y.h", "src/a/gen/x.cpp",
            "src/gen/x.generated.cpp", "build/a.cpp", "src/build/b.cpp",
            "src/deep/a/b/c.h",
        ]
        for name in relatives:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text("int x;\n", encoding="utf-8")
        for pattern in ("src/*.h", "src/*/gen", "build/*", "**/*.h",
                        "*.generated.cpp"):
            with self.subTest(pattern=pattern):
                matcher = ExcludeMatcher(self.root, [pattern])
                expanded = {self._relative(path)
                            for path in matcher.expand()}
                for name in relatives:
                    covered = any(
                        name == entry or name.startswith(entry + "/")
                        for entry in expanded)
                    self.assertEqual(covered, matcher.matches(self.root / name),
                                     "%s vs %s" % (pattern, name))

    def _relative(self, path) -> str:
        """返回相对项目根、以 ``/`` 分隔的路径（断言用）。"""
        return os.path.relpath(str(path), str(self.root)).replace(os.sep, "/")

    def test_expand_keeps_path_semantics_for_component_names(self):
        """``component_names=True`` 时 ``build/`` 仍只匹配项目根下的 build。

        尾随/前导分隔符表达"按路径而不是裸名称"的意图（``matches`` 的
        ``path_like`` 判定）。若 ``expand`` 先做词法归一化再按"无斜杠即裸
        名称"处理，会把任意层级的同名目录也展开出来：交给外部工具的排除
        清单与内部 ``matches`` 过滤就不再是同一集合（``src/build`` 被外部
        工具排除、却仍被内部扫描）。
        """
        for pattern in ("build/", "./build", "/build", "build//"):
            with self.subTest(pattern=pattern):
                matcher = ExcludeMatcher(
                    self.root, [pattern], component_names=True)
                expanded = {self._relative(path) for path in matcher.expand()}
                self.assertEqual({"build"}, expanded)
                self.assertFalse(matcher.matches(self.root / "src" / "build"))
                self.assertTrue(matcher.matches(self.root / "build"))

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
        if paths.is_case_insensitive(self.root):
            self.skipTest("文件系统大小写不敏感（Windows / macOS 默认 APFS）")
        self.assertEqual(self._matched(["BUILD"]), [])

    def test_insensitive_filesystem_folds_case(self):
        """文件系统不区分大小写时（macOS 默认 APFS），模式大小写变体也命中。"""
        with mock.patch("cxx_tools.common.paths._probe_case_insensitive",
                        return_value=True):
            self.assertEqual(self._matched(["BUILD"]), ["build/a.cpp"])
            self.assertTrue(self._matched(["src/BUILD"])
                            == ["src/build/b.cpp"])

    def test_sensitive_filesystem_keeps_case(self):
        """文件系统区分大小写时（Linux ext4）保持严格区分。"""
        if os.name == "nt":
            self.skipTest("Windows 文件系统恒为大小写不敏感")
        with mock.patch("cxx_tools.common.paths._probe_case_insensitive",
                        return_value=False):
            self.assertEqual(self._matched(["BUILD"]), [])

    def test_probe_failure_falls_back_to_sensitive(self):
        """探测失败保守视为敏感，不影响匹配结果。"""
        if os.name == "nt":
            self.skipTest("Windows 文件系统恒为大小写不敏感")
        with mock.patch("cxx_tools.common.paths._probe_case_insensitive",
                        side_effect=OSError("denied")):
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


class TestPlatformAbsolutePathHelper(unittest.TestCase):
    """绝对路径判定走 ``paths.is_absolute_path``（3.13+ Windows rooted path）。

    Python 3.13 起 ``ntpath.isabs("\\foo")`` 返回 False，但 rooted path 的实际
    语义仍是"从当前驱动器根开始"；``ExcludeMatcher`` 若直接调用
    ``os.path.isabs``，排除匹配会与预检/执行层用两套口径。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        paths._CASE_INSENSITIVE_CACHE.clear()
        self.addCleanup(paths._CASE_INSENSITIVE_CACHE.clear)

    def test_matches_uses_platform_absolute_helper(self):
        matcher = ExcludeMatcher(self.root, ["build"])
        self.assertTrue(matcher.matches("build/a.cpp"))
        # 强制把相对路径判成绝对：若 matches 仍用 os.path.isabs（POSIX 上为
        # False），会拼到项目根下并命中；改用 helper 后按当前工作目录解析，
        # 不在项目根内 → 不命中。
        with mock.patch(
                "cxx_tools.common.pathmatch.paths.is_absolute_path",
                return_value=True):
            self.assertFalse(matcher.matches("build/a.cpp"))

    @posix_only("在 POSIX 上模拟 Windows rooted path 语义")
    def test_backslash_rooted_pattern_uses_absolute_semantics(self):
        """``\\build`` 在 Windows 上是 rooted path，不能按根锚定相对模式处理。"""
        with fake_host(True), mock.patch(
                "cxx_tools.common.pathmatch.os.path.lexists",
                return_value=True):
            matcher = ExcludeMatcher(self.root, ["\\build"])
        self.assertIn("\\build", matcher._absolute_patterns)


if __name__ == "__main__":
    unittest.main()
