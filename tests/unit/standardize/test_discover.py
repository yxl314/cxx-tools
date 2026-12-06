# -*- coding: utf-8 -*-
"""standardize/discover 的单元测试。"""

from pathlib import Path
import os
import tempfile
import unittest


from cxx_tools.standardize import discover


class TestDiscover(unittest.TestCase):
    """文件发现与路径黑名单。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, text="int main() { return 0; }\n"):
        path = self.root / name
        if not path.parent.is_dir():
            os.makedirs(str(path.parent))
        path.write_text(text, encoding="utf-8")

    def test_discover_files_applies_directory_and_file_blacklist(self):
        self._write("src/a.cpp")
        self._write("src/b.h")
        self._write("third_party/c.cpp")
        self._write("src/generated/d.cpp")
        cfg = {
            "root": str(self.root),
            "paths": [str(self.root / "src"), str(self.root / "third_party")],
            "exclude": ["third_party", "generated"],
            "build_dir": str(self.root / "build"),
            "stage_dir": str(self.root / ".standardize"),
        }
        files = discover.discover_files(cfg)
        relatives = sorted(
            os.path.relpath(path, str(self.root)).replace(os.sep, "/")
            for path in files)
        self.assertEqual(relatives, ["src/a.cpp", "src/b.h"])

    def test_discover_files_excludes_test_project_build_dir(self):
        """缺陷 S17：测试工程构建目录里的生成源文件不能被当源码发现。"""
        self._write("src/main.cpp")
        self._write("build/standardize-tests/moc_gen.cpp")
        cfg = {
            "root": str(self.root),
            "paths": [str(self.root)],
            "exclude": [],
            "build_dir": str(self.root / "build" / "standardize"),
            "stage_dir": str(self.root / ".standardize"),
            "test_project": {
                "build_dir": str(self.root / "build" / "standardize-tests")},
        }
        relatives = sorted(
            os.path.relpath(path, str(self.root)).replace(os.sep, "/")
            for path in discover.discover_files(cfg))
        self.assertEqual(relatives, ["src/main.cpp"])

    def test_discover_files_applies_glob_blacklist(self):
        self._write("src/a.cpp")
        self._write("src/a.generated.cpp")
        self._write("src/gen/b.cpp")
        cfg = {"root": str(self.root), "paths": [str(self.root / "src")],
               "exclude": ["*.generated.cpp", "src/gen/*"],
               "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        relatives = sorted(
            os.path.relpath(path, str(self.root)).replace(os.sep, "/")
            for path in discover.discover_files(cfg))
        self.assertEqual(relatives, ["src/a.cpp"])

    def test_discover_files_direct_file_target(self):
        self._write("src/a.cpp")
        cfg = {"root": str(self.root), "paths": [str(self.root / "src/a.cpp")],
               "exclude": [], "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        self.assertEqual(discover.discover_files(cfg),
                         [str(self.root / "src/a.cpp")])

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_discover_files_skips_symlink(self):
        self._write("src/a.cpp")
        link = self.root / "src" / "link.cpp"
        os.symlink(str(self.root / "src" / "a.cpp"), str(link))
        cfg = {"root": str(self.root), "paths": [str(self.root / "src")],
               "exclude": [], "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        self.assertNotIn(str(link), discover.discover_files(cfg))

    def test_discover_files_skips_fixed_and_absolute_excludes(self):
        self._write("src/a.cpp")
        self._write("build/generated.cpp")
        cfg = {"root": str(self.root), "paths": [str(self.root)],
               "exclude": [str(self.root / "src" / "a.cpp")],
               "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        self.assertEqual(discover.discover_files(cfg), [])

    def test_discover_files_rejects_missing_and_outside_paths(self):
        from cxx_tools.standardize.errors import StandardizeError
        cfg = {"root": str(self.root), "paths": [str(self.root / "missing")],
               "exclude": [], "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        with self.assertRaises(StandardizeError):
            discover.discover_files(cfg)
        cfg["paths"] = [str(self.root.parent)]
        with self.assertRaises(StandardizeError):
            discover.discover_files(cfg)

    def test_discover_files_deduplicates_overlapping_targets(self):
        self._write("src/a.cpp")
        cfg = {"root": str(self.root),
               "paths": [str(self.root), str(self.root / "src")],
               "exclude": [], "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        self.assertEqual(discover.discover_files(cfg),
                         [str(self.root / "src" / "a.cpp")])

    def test_discover_files_ignores_special_entries(self):
        from unittest import mock
        self._write("src/a.cpp")
        special = self.root / "src" / "special.bin"
        special.write_text("x", encoding="utf-8")
        real_isfile = os.path.isfile
        real_isdir = os.path.isdir

        def fake_isfile(path):
            if os.path.basename(path) == "special.bin":
                return False
            return real_isfile(path)

        def fake_isdir(path):
            if os.path.basename(path) == "special.bin":
                return False
            return real_isdir(path)

        cfg = {"root": str(self.root), "paths": [str(self.root / "src")],
               "exclude": [], "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        with mock.patch.object(discover.os.path, "isfile",
                               side_effect=fake_isfile), \
                mock.patch.object(discover.os.path, "isdir",
                                  side_effect=fake_isdir):
            files = discover.discover_files(cfg)
        self.assertEqual(files, [str(self.root / "src" / "a.cpp")])

    def test_discover_files_skips_files_without_source_suffix(self):
        self._write("src/a.cpp")
        self._write("src/readme.txt")
        cfg = {"root": str(self.root), "paths": [str(self.root / "src")],
               "exclude": [], "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        self.assertEqual(discover.discover_files(cfg),
                         [str(self.root / "src" / "a.cpp")])

    def test_discover_files_matches_suffix_case_insensitively(self):
        """Windows 风格的 .CPP/.HPP 也要被发现（与 audit 的源码枚举一致）。"""
        self._write("src/UPPER.CPP")
        self._write("src/Header.HPP")
        cfg = {"root": str(self.root), "paths": [str(self.root / "src")],
               "exclude": [], "build_dir": str(self.root / "build"),
               "stage_dir": str(self.root / ".standardize")}
        self.assertEqual(
            sorted(discover.discover_files(cfg)),
            [str(self.root / "src" / "Header.HPP"),
             str(self.root / "src" / "UPPER.CPP")])


if __name__ == "__main__":
    unittest.main()
