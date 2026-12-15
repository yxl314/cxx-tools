# -*- coding: utf-8 -*-
"""``cxx_tools.audit.sources`` 的单元测试。"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock


from cxx_tools.common import host
from cxx_tools.audit.sources import iter_sources
from cxx_tools.common.cpp import strip_cpp_literals
from tests.support.pkg.fake_host import fake_host


class TestSources(unittest.TestCase):
    """源码枚举与 C++ 词法处理。"""

    def test_iter_sources_explicit_file_respects_excludes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "a.cpp").write_text(
                "int main() { return 0; }\n", encoding="utf-8")
            self.assertEqual(
                iter_sources(root, ["src/a.cpp"], ["src/a.cpp"]), [])

    def test_iter_sources_missing_directory_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(iter_sources(Path(tmp), ["missing"], []), [])

    def test_iter_sources_collects_source_files_sorted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            for name in ("b.cpp", "a.h"):
                (root / "src" / name).write_text("int x;\n", encoding="utf-8")
            (root / "src" / "note.txt").write_text("x\n", encoding="utf-8")
            found = iter_sources(root, ["src"], [])
            self.assertEqual([path.name for path in found], ["a.h", "b.cpp"])

    def test_iter_sources_excludes_glob_file_pattern(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "gen").mkdir(parents=True)
            (root / "src" / "keep.cpp").write_text(
                "int a;\n", encoding="utf-8")
            (root / "src" / "gen" / "x.generated.cpp").write_text(
                "int b;\n", encoding="utf-8")
            found = iter_sources(root, ["src"], ["*.generated.cpp"])
            self.assertEqual([path.name for path in found], ["keep.cpp"])

    def test_iter_sources_excludes_glob_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "gen1").mkdir(parents=True)
            (root / "src" / "gen2").mkdir(parents=True)
            (root / "src" / "keep.cpp").write_text(
                "int a;\n", encoding="utf-8")
            for name in ("gen1", "gen2"):
                (root / "src" / name / "x.cpp").write_text(
                    "int b;\n", encoding="utf-8")
            found = iter_sources(root, ["src"], ["src/gen*"])
            self.assertEqual([path.name for path in found], ["keep.cpp"])

    def test_iter_sources_excludes_directory_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "skip").mkdir(parents=True)
            (root / "src" / "keep.cpp").write_text("int x;\n", encoding="utf-8")
            (root / "src" / "skip" / "a.cpp").write_text(
                "int y;\n", encoding="utf-8")
            found = iter_sources(root, ["src"], ["src/skip"])
            self.assertEqual([path.name for path in found], ["keep.cpp"])

    def test_strip_cpp_literals_removes_comment_and_string_content(self):
        text = ('int x; // comment\nconst char *s = "// not comment";'
                ' /* block */')
        out = strip_cpp_literals(text)
        self.assertNotIn("comment", out)
        self.assertNotIn("not comment", out)
        self.assertIn("int x;", out)

    def test_strip_cpp_literals_preserves_length_and_newlines(self):
        text = 'const char* s = "a\\\nb";\nenum class X {};\n'
        stripped = strip_cpp_literals(text)
        self.assertEqual(len(stripped), len(text))
        self.assertEqual(stripped.count("\n"), text.count("\n"))

    def test_strip_cpp_literals_trailing_backslash_keeps_length(self):
        text = 'const char* s = "abc\\'
        self.assertEqual(len(strip_cpp_literals(text)), len(text))


    def test_iter_sources_explicit_source_file_is_collected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src" / "a.cpp"
            source.parent.mkdir()
            source.write_text("int main() { return 0; }\n", encoding="utf-8")
            self.assertEqual(iter_sources(root, ["src/a.cpp"], []),
                             [source.resolve()])

    def test_strip_cpp_literals_handles_char_literal(self):
        text = "char c = 'x';\n"
        out = strip_cpp_literals(text)
        self.assertEqual(len(out), len(text))
        self.assertNotIn("'x'", out)

    def test_strip_cpp_literals_handles_escaped_char_in_string(self):
        text = 'const char* s = "a\\tb";\n'
        out = strip_cpp_literals(text)
        self.assertEqual(len(out), len(text))


class TestExcludesCaseSensitivity(unittest.TestCase):
    """excludes 比较随文件系统大小写语义变化（bug-hunt task-18）。"""

    def _collect(self, windows):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Build").mkdir()
            (root / "Build" / "a.cpp").write_text("int a;\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "b.cpp").write_text("int b;\n", encoding="utf-8")
            # ``ExcludeMatcher`` 现在按真实文件系统探测大小写语义（macOS
            # 的 APFS 默认不敏感），并在**构造时**缓存结果。只 fake_host 模拟
            # 平台不够：mac 上真实探测会得到"不敏感"，与期望的 POSIX 语义
            # 相反。这里显式覆盖探测结果；patch 必须包住整个 iter_sources
            # 调用（构造 matcher 发生在其中），三端才确定性通过。
            with mock.patch(
                    "cxx_tools.common.pathmatch.paths.is_case_insensitive",
                    return_value=windows), fake_host(windows):
                found = iter_sources(root, ["."], ["build"])
        return sorted(path.relative_to(root).as_posix() for path in found)

    def test_case_folding_filesystem_excludes_differently_cased_dir(self):
        # 模拟 Windows：路径折叠为小写，excludes 写 "build" 也要排除 "Build"。
        self.assertEqual(self._collect(True), ["src/b.cpp"])

    @unittest.skipIf(host.is_windows(),
                     "Windows 的 Path.resolve 会按文件系统真实大小写归一，"
                     "无法在 Windows 上模拟 POSIX 大小写敏感语义")
    def test_case_sensitive_filesystem_keeps_other_case(self):
        # 模拟 POSIX：路径不折叠，大小写不同不视为同一路径。
        self.assertEqual(self._collect(False),
                         ["Build/a.cpp", "src/b.cpp"])


class TestStripRawStrings(unittest.TestCase):
    """C++ 原始字符串（含内嵌引号）不能漏进规则扫描。"""

    def test_raw_string_with_embedded_quotes_is_masked(self):
        text = 'const char* s = R"(a " b std::move(x))";\n'
        out = strip_cpp_literals(text)
        self.assertNotIn("std::move", out)
        self.assertEqual(len(out), len(text))
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_raw_string_with_delimiter_is_masked(self):
        text = 'auto s = u8R"delim(alpha "beta")delim";\nint x;\n'
        out = strip_cpp_literals(text)
        self.assertNotIn("beta", out)
        self.assertIn("int x;", out)
        self.assertEqual(len(out), len(text))


class TestSymlinkedProjectRoot(unittest.TestCase):
    """项目根是符号链接时 excludes 仍要生效（bug-hunt 2026-12-15）。

    ``iter_sources`` 旧实现先把 ``project.sources`` 解析成真实路径再交给
    ``ExcludeMatcher``；而 matcher 以项目根的原始写法为基准，两者不一致时
    路径会被算成"项目根之外"，相对 excludes 被静默跳过（``build/``、
    ``src/skip`` 等目录仍被扫描）。
    """

    def test_excludes_apply_when_project_root_is_a_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real-project"
            (real / "src" / "skip").mkdir(parents=True)
            (real / "src" / "keep.cpp").write_text(
                "int a;\n", encoding="utf-8")
            (real / "src" / "skip" / "x.cpp").write_text(
                "int b;\n", encoding="utf-8")
            link = base / "link-project"
            try:
                link.symlink_to(real, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("platform does not support directory symlinks")
            found = iter_sources(link, ["src"], ["src/skip"])
        self.assertEqual([path.name for path in found], ["keep.cpp"])

    def test_glob_excludes_apply_when_project_root_is_a_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real-project"
            (real / "src" / "gen").mkdir(parents=True)
            (real / "src" / "keep.cpp").write_text(
                "int a;\n", encoding="utf-8")
            (real / "src" / "gen" / "x.cpp").write_text(
                "int b;\n", encoding="utf-8")
            link = base / "link-project"
            try:
                link.symlink_to(real, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("platform does not support directory symlinks")
            found = iter_sources(link, ["src"], ["src/gen*"])
        self.assertEqual([path.name for path in found], ["keep.cpp"])


if __name__ == "__main__":
    unittest.main()
