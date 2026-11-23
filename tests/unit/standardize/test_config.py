# -*- coding: utf-8 -*-
"""standardize/config 的单元测试。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest


from cxx_tools.standardize import config
from cxx_tools.common.errors import ConfigError
from cxx_tools.standardize.errors import StandardizeError


class TestConfig(unittest.TestCase):
    """standardize.toml 的公开解析行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _load(self, text):
        path = self.root / "standardize.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path), str(self.root))

    def test_load_accepts_utf8_bom(self):
        cfg = self._load('[standardize]\njobs = 2\n')
        # _load 用 write_text 写；这里再单独验证带 BOM 的字节内容。
        path = self.root / "bom.toml"
        path.write_bytes(b"\xef\xbb\xbf[standardize]\njobs = 3\n")
        bom_cfg = config.load_config(str(path), str(self.root))
        self.assertEqual(cfg["jobs"], 2)
        self.assertEqual(bom_cfg["jobs"], 3)

    def test_load_config_missing_file_uses_defaults(self):
        cfg = config.load_config(None, str(self.root))
        self.assertEqual(cfg["jobs"], 4)
        self.assertTrue(cfg["tidy"])
        self.assertTrue(cfg["format"])
        self.assertEqual(cfg["qmake_args"], [])
        self.assertEqual(cfg["cmake_args"], [])

    def test_load_compile_database_argument_passthrough(self):
        cfg = self._load(
            '[standardize]\n'
            'qmake_args = ["-after", "CONFIG-=precompile_header"]\n'
            'cmake_args = ["-DFOO=1", "-DBAR=ON"]\n')
        self.assertEqual(cfg["qmake_args"],
                         ["-after", "CONFIG-=precompile_header"])
        self.assertEqual(cfg["cmake_args"], ["-DFOO=1", "-DBAR=ON"])

    def test_load_tidy_apply_default_and_override(self):
        self.assertTrue(self._load("[standardize]\n")["tidy_apply"])
        self.assertFalse(
            self._load("[standardize]\ntidy_apply = false\n")["tidy_apply"])

    def test_load_rejects_invalid_tidy_apply(self):
        for value in ('"false"', '1'):
            with self.assertRaises(ConfigError):
                self._load(
                    "[standardize]\ntidy_apply = {0}\n".format(value))

    def test_load_header_steps_defaults_to_false(self):
        cfg = config.load_config(None, str(self.root))
        self.assertFalse(cfg["header_steps"])

    def test_load_header_steps_override(self):
        self.assertTrue(
            self._load("[standardize]\nheader_steps = true\n")
            ["header_steps"])
        self.assertFalse(
            self._load("[standardize]\nheader_steps = false\n")
            ["header_steps"])

    def test_load_rejects_invalid_header_steps(self):
        for value in ('"true"', '1'):
            with self.assertRaises(ConfigError):
                self._load(
                    "[standardize]\nheader_steps = {0}\n".format(value))

    def test_load_explicit_tool_config_files(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "style.yaml").write_text("BasedOnStyle: LLVM\n",
                                          encoding="utf-8")
        (tools / "checks.yaml").write_text("Checks: '-*'\n",
                                           encoding="utf-8")
        cfg = self._load(
            '[standardize]\n'
            'clang_format_config = "tools/style.yaml"\n'
            'clang_tidy_config = "tools/checks.yaml"\n')
        self.assertEqual(cfg["clang_format_config"],
                         str(tools / "style.yaml"))
        self.assertEqual(cfg["clang_tidy_config"],
                         str(tools / "checks.yaml"))

    def test_load_tool_config_files_default_to_none(self):
        cfg = self._load("[standardize]\n")
        self.assertIsNone(cfg["clang_format_config"])
        self.assertIsNone(cfg["clang_tidy_config"])

    def test_load_rejects_invalid_tool_config_files(self):
        for line in ('clang_format_config = "tools/missing.yaml"',
                     'clang_tidy_config = "tools/missing.yaml"',
                     'clang_format_config = ""',
                     'clang_tidy_config = 3'):
            with self.assertRaises(ConfigError):
                self._load("[standardize]\n" + line + "\n")

    def test_load_clang_tidy_string_keeps_single_candidate(self):
        cfg = self._load('[standardize]\nclang_tidy = "clang-tidy-17"\n')
        self.assertEqual(cfg["clang_tidy_candidates"], ["clang-tidy-17"])

    def test_load_clang_tidy_candidate_list_preserves_order(self):
        cfg = self._load(
            '[standardize]\n'
            'clang_tidy = ["clang-tidy-17", "clang-tidy"]\n')
        self.assertEqual(cfg["clang_tidy_candidates"],
                         ["clang-tidy-17", "clang-tidy"])

    def test_load_rejects_invalid_clang_tidy_candidates(self):
        for value in ('[]', '[""]', '[1]', '3', '{ name = "x" }'):
            with self.assertRaises(ConfigError):
                self._load('[standardize]\nclang_tidy = {0}\n'.format(value))

    def test_resolve_clang_tidy_uses_first_existing_candidate(self):
        from unittest import mock
        cfg = {"clang_tidy_candidates": ["c1", "c2"]}

        def which(name):
            return "/fake/" + name if name == "c2" else None

        with mock.patch("cxx_tools.standardize.config.shutil.which",
                        side_effect=which):
            self.assertEqual(config.resolve_clang_tidy(cfg), "/fake/c2")

    def test_resolve_clang_tidy_lists_tried_candidates(self):
        from unittest import mock
        cfg = {"clang_tidy_candidates": ["c1", "c2"]}
        with mock.patch("cxx_tools.standardize.config.shutil.which",
                        return_value=None):
            with self.assertRaises(StandardizeError) as caught:
                config.resolve_clang_tidy(cfg)
        self.assertIn("c1, c2", str(caught.exception))

    def test_load_rejects_invalid_compile_database_arguments(self):
        with self.assertRaises(ConfigError):
            self._load('[standardize]\nqmake_args = "CONFIG-=x"\n')
        with self.assertRaises(ConfigError):
            self._load('[standardize]\ncmake_args = [1]\n')

    def test_load_explicit_values(self):
        (self.root / "src").mkdir()
        cfg = self._load(
            '[standardize]\npaths = ["src"]\n'
            'exclude = ["third_party", "generated/**"]\njobs = 2\n'
            'diff = "changes.diff"\nbuild_dir = "build/std"\n'
            'auto_compile_commands = false\n')
        self.assertEqual(cfg["paths"], [str(self.root / "src")])
        self.assertEqual(cfg["jobs"], 2)
        self.assertFalse(cfg["auto_compile_commands"])

    def test_load_empty_paths_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load("[standardize]\npaths = []\n")

    def test_load_unknown_key_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load("[standardize]\nunknown = true\n")

    def test_load_stage_dir_that_is_a_file_is_rejected(self):
        (self.root / ".standardize").write_text("x\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._load('[standardize]\nstage_dir = ".standardize"\n')

    def test_load_config_rejects_invalid_documents(self):
        path = self.root / "standardize.toml"
        path.write_text("bad = [", encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))
        path.write_text("[other]\nx = 1\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))
        path.write_text("", encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))
        path.write_text("standardize = 1\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))

    def test_load_config_rejects_unreadable_file_and_missing_paths(self):
        from unittest import mock
        path = self.root / "standardize.toml"
        path.write_text("[standardize]\n", encoding="utf-8")
        with mock.patch("cxx_tools.common.config.load_file",
                        side_effect=OSError("denied")):
            with self.assertRaises(ConfigError):
                config.load_config(str(path), str(self.root))
        with self.assertRaises(ConfigError):
            config.load_config(str(self.root / "missing.toml"),
                               str(self.root))
        with self.assertRaises(ConfigError):
            config.load_config(None, str(self.root / "missing"))

    def test_load_config_rejects_invalid_fields(self):
        cases = [
            "[standardize]\njobs = true\n",
            "[standardize]\njobs = -1\n",
            "[standardize]\ntidy = \"yes\"\n",
            "[standardize]\ncmake = 1\n",
            "[standardize]\ncmake = \"\"\n",
            "[standardize]\nexclude = \"x\"\n",
            "[standardize]\nexclude = [\"\"]\n",
            "[standardize]\nunknown = 1\n",
            "[standardize]\npaths = []\n",
            "[standardize]\nproject_file = 1\n",
            "[standardize]\nproject_file = \"missing.pro\"\n",
        ]
        for text in cases:
            path = self.root / "bad.toml"
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(ConfigError):
                config.load_config(str(path), str(self.root))

    def test_load_config_rejects_paths_with_wrong_types(self):
        (self.root / "build-file").write_text("x\n", encoding="utf-8")
        path = self.root / "bad.toml"
        path.write_text('[standardize]\nbuild_dir = "build-file"\n',
                       encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))
        path.write_text('[standardize]\nstage_dir = "build-file"\n',
                        encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))
        (self.root / "diff-dir").mkdir()
        path.write_text('[standardize]\ndiff = "diff-dir"\n',
                        encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))

    def test_load_config_skips_path_existence_for_apply(self):
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\npaths = ["missing"]\n',
                        encoding="utf-8")
        cfg = config.load_config(str(path), str(self.root),
                                 require_paths=False)
        self.assertEqual(cfg["paths"], [str(self.root / "missing")])

    def test_load_config_resolves_windows_qmake_alias(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeWhich, FakeWindowsHost
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\nqmake = "qmake5"\n',
                        encoding="utf-8")
        with FakeWindowsHost(config.host, True), mock.patch(
                "shutil.which", side_effect=FakeWhich("qmake-qt5")):
            cfg = config.load_config(str(path), str(self.root))
        self.assertEqual(cfg["qmake"], "qmake-qt5")
        path.write_text('[standardize]\nqmake = "qmake5"\n',
                        encoding="utf-8")
        with FakeWindowsHost(config.host, True), mock.patch(
                "shutil.which", return_value=None):
            cfg = config.load_config(str(path), str(self.root))
        self.assertEqual(cfg["qmake"], "qmake5")

    def test_load_config_defaults_root_to_cwd(self):
        import os
        old = os.getcwd()
        os.chdir(str(self.root))
        try:
            cfg = config.load_config(None)
        finally:
            os.chdir(old)
        self.assertEqual(cfg["root"], str(self.root))

    def test_load_config_accepts_existing_project_file(self):
        (self.root / "app.pro").write_text("SOURCES += a.cpp\n",
                                           encoding="utf-8")
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\nproject_file = "app.pro"\n',
                        encoding="utf-8")
        cfg = config.load_config(str(path), str(self.root))
        self.assertEqual(cfg["project_file"], str(self.root / "app.pro"))

    def test_load_config_requires_existing_paths_by_default(self):
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\npaths = ["missing"]\n',
                        encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path), str(self.root))

    def test_load_extensions_defaults_to_empty(self):
        cfg = config.load_config(None, str(self.root))
        self.assertEqual(cfg["extensions"], [])

    def test_load_extensions_accepts_command_entries(self):
        cfg = self._load(
            '[standardize]\n'
            'extensions = [\n'
            '  { name = "project-extra", '
            'check = ["python3", "tools/check.py", "--check"], '
            'apply = ["python3", "tools/check.py", "--apply"], '
            'timeout_sec = 30 },\n'
            '  { name = "project-default", check = ["true"], '
            'apply = ["true"] },\n'
            ']\n')
        self.assertEqual(
            [item["name"] for item in cfg["extensions"]],
            ["project-extra", "project-default"])
        self.assertEqual(cfg["extensions"][0]["check"],
                         ["python3", "tools/check.py", "--check"])
        self.assertEqual(cfg["extensions"][0]["apply"],
                         ["python3", "tools/check.py", "--apply"])
        self.assertEqual(cfg["extensions"][0]["timeout_sec"], 30)
        self.assertEqual(cfg["extensions"][1]["timeout_sec"], 300)
        # 外部命令扩展不再有 kind/options 这类内置扩展字段。
        self.assertNotIn("kind", cfg["extensions"][0])
        self.assertNotIn("options", cfg["extensions"][0])

    def test_load_extensions_keeps_declaration_order(self):
        cfg = self._load(
            '[standardize]\n'
            'extensions = [\n'
            '  { name = "second", check = ["b"], apply = ["b"] },\n'
            '  { name = "first", check = ["a"], apply = ["a"] },\n'
            ']\n')
        self.assertEqual([item["name"] for item in cfg["extensions"]],
                         ["second", "first"])

    def test_load_extensions_rejects_non_table_entries(self):
        for text in (
                '[standardize]\nextensions = ["missing"]\n',
                '[standardize]\nextensions = [1]\n',
                '[standardize]\nextensions = [true]\n'):
            with self.assertRaises(ConfigError):
                self._load(text)

    def test_load_extensions_rejects_duplicate_names(self):
        with self.assertRaisesRegex(ConfigError, "duplicate extension"):
            self._load(
                '[standardize]\nextensions = [\n'
                '  { name = "x", check = ["a"], apply = ["a"] },\n'
                '  { name = "x", check = ["b"], apply = ["b"] },\n'
                ']\n')

    def test_load_extensions_rejects_unknown_command_keys(self):
        for body in (
                '{ name = "x", check = ["x"], apply = ["x"], tab_width = 4 }',
                '{ name = "x", check = ["x"], apply = ["x"], kind = "command" }',
                '{ name = "x", check = ["x"], apply = ["x"], options = {} }'):
            with self.assertRaises(ConfigError):
                self._load('[standardize]\nextensions = [' + body + ']\n')

    def test_load_extensions_rejects_invalid_command_entries(self):
        bodies = (
                '{ name = "x", apply = ["x"] }',
                '{ name = "x", check = ["x"] }',
                '{ name = "x", check = "x", apply = ["x"] }',
                '{ name = "x", check = [], apply = ["x"] }',
                '{ name = "x", check = ["x"], apply = ["x"], timeout_sec = 0 }',
                '{ name = "x", check = ["x"], apply = ["x"], unknown = true }',
                '{}',
        )
        for body in bodies:
            with self.assertRaises(ConfigError):
                self._load('[standardize]\nextensions = [' + body + ']\n')


class TestConfigExtends(unittest.TestCase):
    """standardize.toml 的 extends 配置继承。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, relative, text):
        """写一个配置文件，返回路径。"""
        path = self.root / relative
        if not path.parent.is_dir():
            os.makedirs(str(path.parent))
        path.write_text(text, encoding="utf-8")
        return path

    def _load(self, text, path="standardize.toml"):
        """写 main 配置并加载。"""
        config_path = self._write(path, text)
        return config.load_config(str(config_path), str(self.root))

    def test_extends_merges_parent_and_child_wins(self):
        (self.root / "src").mkdir()
        self._write("tools/base.toml",
                    '[standardize]\npaths = ["src"]\n'
                    'exclude = ["third_party"]\njobs = 2\ntidy = false\n'
                    'qmake = "qmake6"\n')
        cfg = self._load(
            '[standardize]\nextends = "tools/base.toml"\n'
            'jobs = 3\nexclude = ["generated"]\n')
        self.assertEqual(cfg["jobs"], 3)
        self.assertEqual(cfg["exclude"], ["generated"])
        self.assertEqual(cfg["paths"], [str(self.root / "src")])
        self.assertFalse(cfg["tidy"])
        self.assertEqual(cfg["qmake"], "qmake6")

    def test_extends_list_merges_in_order(self):
        self._write("a.toml",
                    '[standardize]\nexclude = ["third_party"]\n'
                    'qmake = "qmake-a"\n')
        self._write("b.toml",
                    '[standardize]\nqmake = "qmake-b"\ntidy = false\n')
        cfg = self._load(
            '[standardize]\nextends = ["a.toml", "b.toml"]\n')
        # 后出现的父覆盖先出现的；未覆盖的键保留。
        self.assertEqual(cfg["qmake"], "qmake-b")
        self.assertFalse(cfg["tidy"])
        self.assertEqual(cfg["exclude"], ["third_party"])

    def test_extends_relative_to_current_file(self):
        self._write("tools/level2.toml", '[standardize]\njobs = 7\n')
        self._write("tools/level1.toml",
                    '[standardize]\nextends = "level2.toml"\n'
                    'qmake = "qmake-level1"\n')
        cfg = self._load('[standardize]\nextends = "tools/level1.toml"\n')
        self.assertEqual(cfg["jobs"], 7)
        self.assertEqual(cfg["qmake"], "qmake-level1")

    def test_extends_detects_cycle(self):
        self._write("a.toml", '[standardize]\nextends = "b.toml"\n')
        self._write("b.toml", '[standardize]\nextends = "a.toml"\n')
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\nextends = "a.toml"\n')
        self.assertIn("cycle", str(caught.exception))

    def test_extends_detects_self_cycle(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\nextends = "standardize.toml"\n')
        self.assertIn("cycle", str(caught.exception))

    def test_extends_depth_limit(self):
        depth = config.MAX_EXTENDS_DEPTH
        for index in range(depth + 1):
            if index == depth:
                text = "[standardize]\njobs = 1\n"
            else:
                text = ('[standardize]\nextends = "f{0}.toml"\n'.format(
                    index + 1))
            self._write("chain/f{0}.toml".format(index), text)
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\nextends = "chain/f0.toml"\n')
        self.assertIn("too deep", str(caught.exception))

    def test_extends_missing_parent_is_rejected(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\nextends = "tools/missing.toml"\n')
        self.assertIn("config file not found", str(caught.exception))

    def test_extends_rejects_invalid_values(self):
        for value in ('""', '[]', '[1]', '3', '{}'):
            with self.assertRaises(ConfigError):
                self._load('[standardize]\nextends = {0}\n'.format(value))

    def test_extends_rejects_unknown_key_in_parent(self):
        self._write("tools/base.toml",
                    '[standardize]\nunknown_parent_key = 1\n')
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\nextends = "tools/base.toml"\n')
        self.assertIn("unknown_parent_key", str(caught.exception))

    def test_extends_requires_standardize_table_in_parent(self):
        self._write("tools/base.toml", "[other]\nx = 1\n")
        with self.assertRaises(ConfigError):
            self._load('[standardize]\nextends = "tools/base.toml"\n')

    def test_extends_replaces_extensions_array(self):
        self._write("tools/base.toml",
                    '[standardize]\n'
                    'extensions = [{ name = "base", check = ["a"], '
                    'apply = ["a"] }]\n')
        cfg = self._load(
            '[standardize]\nextends = "tools/base.toml"\n'
            'extensions = [{ name = "child", check = ["b"], '
            'apply = ["b"] }]\n')
        self.assertEqual([item["name"] for item in cfg["extensions"]],
                         ["child"])

    def test_extends_path_fields_resolve_against_project_root(self):
        (self.root / "src").mkdir()
        self._write("tools/base.toml", '[standardize]\npaths = ["src"]\n')
        cfg = self._load('[standardize]\nextends = "tools/base.toml"\n')
        self.assertEqual(cfg["paths"], [str(self.root / "src")])


class TestCommonConfig(unittest.TestCase):
    """同目录 cxx_tools.toml 给缺失键提供默认值，显式配置优先。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "standardize.toml"
        self.common_path = self.root / "cxx_tools.toml"

    def tearDown(self):
        self._tmp.cleanup()

    def _load(self, text="[standardize]\n"):
        self.config_path.write_text(text, encoding="utf-8")
        return config.load_config(
            str(self.config_path), str(self.root), require_paths=False)

    def _write_common(self, text):
        self.common_path.write_text(text, encoding="utf-8")

    def test_common_values_fill_missing_keys(self):
        """build_dir/jobs/工具/clang_tidy/参数数组从公共配置继承。"""
        self._write_common(
            'build_dir = "build/shared"\n'
            'jobs = 6\n'
            'cmake = "cmake-custom"\n'
            'qmake = "qmake-custom"\n'
            'make = "make-custom"\n'
            'clang_tidy = ["clang-tidy-18", "clang-tidy"]\n'
            'cmake_args = ["-DCMAKE_BUILD_TYPE=Release"]\n'
            'qmake_args = ["-after", "CONFIG-=precompile_header"]\n')
        cfg = self._load()
        self.assertEqual(str(self.root / "build" / "shared"), cfg["build_dir"])
        self.assertEqual(6, cfg["jobs"])
        self.assertEqual("cmake-custom", cfg["cmake"])
        self.assertEqual("qmake-custom", cfg["qmake"])
        self.assertEqual("make-custom", cfg["make"])
        self.assertEqual(["clang-tidy-18", "clang-tidy"],
                         cfg["clang_tidy_candidates"])
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Release"], cfg["cmake_args"])
        self.assertEqual(["-after", "CONFIG-=precompile_header"],
                         cfg["qmake_args"])

    def test_common_clang_tidy_string_is_one_candidate(self):
        """公共配置的 clang_tidy 字符串等价于单元素候选列表。"""
        self._write_common('clang_tidy = "clang-tidy-17"\n')
        self.assertEqual(["clang-tidy-17"],
                         self._load()["clang_tidy_candidates"])

    def test_explicit_keys_win_over_common(self):
        """工具配置显式写出的键优先于公共配置。"""
        self._write_common(
            'build_dir = "build/shared"\njobs = 6\ncmake = "common-cmake"\n'
            'clang_tidy = "common-tidy"\ncmake_args = ["-DCOMMON=1"]\n')
        cfg = self._load(
            '[standardize]\nbuild_dir = "build/mine"\njobs = 2\n'
            'cmake = "mine-cmake"\nclang_tidy = "mine-tidy"\n'
            'cmake_args = ["-DMINE=1"]\n')
        self.assertEqual(str(self.root / "build" / "mine"), cfg["build_dir"])
        self.assertEqual(2, cfg["jobs"])
        self.assertEqual("mine-cmake", cfg["cmake"])
        self.assertEqual(["mine-tidy"], cfg["clang_tidy_candidates"])
        self.assertEqual(["-DMINE=1"], cfg["cmake_args"])

    def test_common_absent_keeps_existing_defaults(self):
        """没有公共配置时默认值不变。"""
        cfg = self._load()
        self.assertEqual(4, cfg["jobs"])
        self.assertEqual(str(self.root / "build" / "standardize"),
                         cfg["build_dir"])
        self.assertEqual("cmake", cfg["cmake"])
        self.assertEqual("make", cfg["make"])
        self.assertEqual(["clang-tidy"], cfg["clang_tidy_candidates"])
        self.assertEqual([], cfg["cmake_args"])
        self.assertEqual([], cfg["qmake_args"])

    def test_invalid_common_raises_with_path_and_key(self):
        """公共配置非法时报配置错误，信息含文件路径与键名。"""
        self._write_common('jobs = 0\n')
        with self.assertRaises(ConfigError) as caught:
            self._load()
        message = str(caught.exception)
        self.assertIn("jobs", message)
        self.assertIn(str(self.common_path), message)


if __name__ == "__main__":
    unittest.main()
