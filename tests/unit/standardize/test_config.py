# -*- coding: utf-8 -*-
"""standardize/config 的单元测试。"""

from pathlib import Path
import os
import shutil
import tempfile
import unittest


from cxx_tools.standardize import config
from cxx_tools.common.errors import ConfigError
from cxx_tools.standardize.errors import StandardizeError


def _try_symlink(target, link):
    """创建符号链接；平台不支持时返回 False（调用方 skip）。"""
    try:
        os.symlink(str(target), str(link))
    except (OSError, NotImplementedError, AttributeError):
        return False
    return True


def _remove_if_exists(path):
    """尽力删除测试留下的文件/链接。"""
    try:
        os.unlink(str(path))
    except OSError:
        pass


class TestConfig(unittest.TestCase):
    """standardize.toml 的公开解析行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_cwd = os.getcwd()
        os.chdir(str(self.root))

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def _load(self, text):
        path = self.root / "standardize.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def test_load_accepts_utf8_bom(self):
        cfg = self._load('[standardize]\njobs = 2\n')
        # _load 用 write_text 写；这里再单独验证带 BOM 的字节内容。
        path = self.root / "bom.toml"
        path.write_bytes(b"\xef\xbb\xbf[standardize]\njobs = 3\n")
        bom_cfg = config.load_config(str(path))
        self.assertEqual(cfg["jobs"], 2)
        self.assertEqual(bom_cfg["jobs"], 3)

    def test_load_config_missing_file_uses_defaults(self):
        cfg = config.load_config(None)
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
        cfg = config.load_config(None)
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

    def test_load_rejects_header_steps_without_format(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load(
                "[standardize]\nformat = false\nheader_steps = true\n")
        self.assertIn("header_steps requires format = true",
                      str(ctx.exception))

    def test_load_allows_header_steps_off_without_format(self):
        cfg = self._load(
            "[standardize]\nformat = false\nheader_steps = false\n")
        self.assertFalse(cfg["format"])
        self.assertFalse(cfg["header_steps"])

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

        with mock.patch("cxx_tools.common.tools.which",
                        side_effect=which):
            self.assertEqual(config.resolve_clang_tidy(cfg), "/fake/c2")

    def test_resolve_clang_tidy_lists_tried_candidates(self):
        from unittest import mock
        cfg = {"clang_tidy_candidates": ["c1", "c2"]}
        with mock.patch("cxx_tools.common.tools.which",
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
            config.load_config(str(path))
        path.write_text("[other]\nx = 1\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path))
        path.write_text("", encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path))
        path.write_text("standardize = 1\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path))

    def test_load_config_rejects_unreadable_file_and_missing_paths(self):
        from unittest import mock
        path = self.root / "standardize.toml"
        path.write_text("[standardize]\n", encoding="utf-8")
        with mock.patch("builtins.open",
                        side_effect=OSError("denied")):
            with self.assertRaises(ConfigError):
                config.load_config(str(path))
        with self.assertRaises(ConfigError):
            config.load_config(str(self.root / "missing.toml"))
    def test_load_config_rejects_invalid_fields(self):
        cases = [
            "[standardize]\njobs = true\n",
            "[standardize]\njobs = -1\n",
            "[standardize]\njobs = 0\n",
            "[standardize]\njobs = \"4\"\n",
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
                config.load_config(str(path))

    def test_load_config_rejects_paths_with_wrong_types(self):
        (self.root / "build-file").write_text("x\n", encoding="utf-8")
        path = self.root / "bad.toml"
        path.write_text('[standardize]\nbuild_dir = "build-file"\n',
                       encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path))
        path.write_text('[standardize]\nstage_dir = "build-file"\n',
                        encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path))
        (self.root / "diff-dir").mkdir()
        path.write_text('[standardize]\ndiff = "diff-dir"\n',
                        encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path))

    def test_load_config_skips_path_existence_for_apply(self):
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\npaths = ["missing"]\n',
                        encoding="utf-8")
        cfg = config.load_config(str(path), require_paths=False)
        self.assertEqual(cfg["paths"], [str(self.root / "missing")])

    def test_load_config_keeps_explicit_windows_qmake_name(self):
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\nqmake = "qmake5"\n',
                        encoding="utf-8")
        from tests.support.ci.fakes import FakeWindowsHost
        with FakeWindowsHost(config.host, True):
            cfg = config.load_config(str(path))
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

    def test_load_config_root_defaults_to_cwd_not_config_dir(self):
        """配置文件位置不影响默认项目根。"""
        config_dir = self.root / "configs"
        config_dir.mkdir()
        path = config_dir / "standardize.toml"
        path.write_text("[standardize]\n", encoding="utf-8")
        import os
        old = os.getcwd()
        os.chdir(str(self.root))
        try:
            cfg = config.load_config(str(path))
        finally:
            os.chdir(old)
        self.assertEqual(cfg["root"], str(self.root))

    def test_load_config_accepts_identical_rename_swap_prefixes(self):
        """S5 后半：旧前缀 == 新前缀 = 仅启用该 kind、不迁移前缀。"""
        cfg = self._load(
            "[standardize]\n"
            'rename_swaps = [["Function", "", ""], ["Member", "t_", "t_"]]\n')
        self.assertEqual(cfg["rename_swaps"],
                         [("Function", "", ""), ("Member", "t_", "t_")])

    def test_load_config_accepts_test_project(self):
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "tests.pro").write_text("TEMPLATE = app\n",
                                         encoding="utf-8")
        cfg = self._load(
            "[standardize]\n"
            "[test_project]\n"
            'build_system = "qmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/tests"\n'
            'project_file = "tests/tests.pro"\n'
            'configure_args = ["-after", "CONFIG+=debug"]\n'
            "build = false\n")
        test = cfg["test_project"]
        self.assertEqual("qmake", test["build_system"])
        self.assertEqual(str(tests), test["source_dir"])
        self.assertEqual(str(self.root / "build" / "tests"),
                         test["build_dir"])
        self.assertEqual(str(tests / "tests.pro"), test["project_file"])
        self.assertEqual(["-after", "CONFIG+=debug"],
                         test["configure_args"])
        self.assertFalse(test["build"])

    def test_load_config_rejects_test_project_without_entry(self):
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n[test_project]\n"
                'project_file = "tests/missing.pro"\n')

    def test_load_config_rejects_unknown_test_project_key(self):
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n[test_project]\nunknown = true\n")

    def _make_tests_dir(self, cmake=True, pro=True):
        """创建测试工程目录，按需放 CMake/qmake 入口。

        Args:
            cmake (bool): 是否放 CMakeLists.txt。
            pro (bool): 是否放 tests.pro。

        Returns:
            Path: 测试工程目录。
        """
        tests = self.root / "tests"
        if not tests.is_dir():
            tests.mkdir()
        if cmake:
            (tests / "CMakeLists.txt").write_text("project(t)\n",
                                                  encoding="utf-8")
        if pro:
            (tests / "tests.pro").write_text("TEMPLATE = app\n",
                                             encoding="utf-8")
        return tests

    def test_load_config_accepts_cmake_test_project(self):
        tests = self._make_tests_dir(cmake=True, pro=False)
        cfg = self._load(
            "[standardize]\n"
            "[test_project]\n"
            'build_system = "cmake"\n'
            'source_dir = "tests"\n'
            'build_dir = "build/cmake-tests"\n'
            'project_file = "tests/CMakeLists.txt"\n'
            'configure_args = ["-DCMAKE_BUILD_TYPE=Debug"]\n'
            'build_args = ["--config", "Debug"]\n'
            'clean_paths = ["build/tests-scratch"]\n'
            "build = true\n")
        test = cfg["test_project"]
        self.assertEqual("cmake", test["build_system"])
        self.assertEqual(str(tests), test["source_dir"])
        self.assertEqual(str(self.root / "build" / "cmake-tests"),
                         test["build_dir"])
        self.assertEqual(str(tests / "CMakeLists.txt"),
                         test["project_file"])
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Debug"],
                         test["configure_args"])
        self.assertEqual(["--config", "Debug"], test["build_args"])
        self.assertEqual([str(self.root / "build" / "tests-scratch")],
                         test["clean_paths"])
        self.assertTrue(test["build"])

    def test_load_config_auto_detects_cmake_test_project(self):
        tests = self._make_tests_dir(cmake=True, pro=False)
        cfg = self._load(
            "[standardize]\n"
            "[test_project]\n"
            'source_dir = "tests"\n')
        test = cfg["test_project"]
        self.assertEqual("cmake", test["build_system"])
        self.assertEqual(str(tests / "CMakeLists.txt"),
                         test["project_file"])

    def test_load_config_auto_detects_qmake_test_project(self):
        tests = self._make_tests_dir(cmake=False, pro=True)
        cfg = self._load(
            "[standardize]\n"
            "[test_project]\n"
            'source_dir = "tests"\n')
        test = cfg["test_project"]
        self.assertEqual("qmake", test["build_system"])
        self.assertEqual(str(tests / "tests.pro"), test["project_file"])

    def test_load_config_auto_detects_from_project_file_name(self):
        # build_system = auto 时先按 project_file 的文件名判断，
        # 不依赖 source_dir 里是否还有其他入口。
        self._make_tests_dir(cmake=False, pro=True)
        cfg = self._load(
            "[standardize]\n"
            "[test_project]\n"
            'source_dir = "tests"\n'
            'project_file = "tests/tests.pro"\n')
        self.assertEqual("qmake", cfg["test_project"]["build_system"])

    def test_load_config_rejects_invalid_test_project_build_system(self):
        self._make_tests_dir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'build_system = "ninja"\n'
                'source_dir = "tests"\n')

    def test_load_config_rejects_cmake_test_project_without_cmakelists(self):
        tests = self.root / "tests"
        tests.mkdir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'build_system = "cmake"\n'
                'source_dir = "tests"\n')

    def test_load_config_rejects_qmake_test_project_without_pro(self):
        tests = self.root / "tests"
        tests.mkdir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'build_system = "qmake"\n'
                'source_dir = "tests"\n')

    def test_load_config_rejects_ambiguous_auto_detection(self):
        self._make_tests_dir(cmake=True, pro=True)
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'source_dir = "tests"\n')

    def test_load_config_rejects_auto_detection_without_entry(self):
        (self.root / "tests").mkdir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'source_dir = "tests"\n')

    def test_load_config_rejects_project_file_for_wrong_build_system(self):
        self._make_tests_dir(cmake=True, pro=True)
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'build_system = "cmake"\n'
                'source_dir = "tests"\n'
                'project_file = "tests/tests.pro"\n')

    def test_load_config_rejects_empty_test_project_project_file(self):
        self._make_tests_dir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'source_dir = "tests"\n'
                'project_file = ""\n')

    def test_load_config_rejects_clean_path_outside_root(self):
        self._make_tests_dir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'source_dir = "tests"\n'
                'clean_paths = ["../outside"]\n')

    def test_load_config_rejects_project_root_as_clean_path(self):
        self._make_tests_dir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n"
                "[test_project]\n"
                'source_dir = "tests"\n'
                'clean_paths = ["."]\n')

    def test_load_config_test_project_defaults_align_with_cxx_ci(self):
        self._make_tests_dir(cmake=True, pro=False)
        cfg = self._load(
            "[standardize]\n"
            "[test_project]\n"
            'source_dir = "tests"\n')
        test = cfg["test_project"]
        # 默认构建目录 = <主工程 build_dir>-tests；source_dir 默认 tests；
        # build_args 不继承主工程。
        self.assertEqual(str(self.root / "build" / "standardize-tests"),
                         test["build_dir"])
        self.assertEqual([], test["build_args"])
        self.assertEqual([], test["clean_paths"])
        self.assertTrue(test["build"])

    def test_load_config_rejects_test_project_source_outside_root(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n[test_project]\n"
                'source_dir = "' + outside + '"\n')

    def test_load_config_rejects_test_project_build_dir_in_source_paths(self):
        """缺陷 S16：测试构建目录不能占用 [standardize].paths 源码目录。"""
        self._make_tests_dir(cmake=True, pro=False)
        (self.root / "src").mkdir()
        with self.assertRaises(ConfigError) as caught:
            self._load(
                "[standardize]\npaths = [\"src\"]\n"
                "[test_project]\n"
                'source_dir = "tests"\n'
                'build_dir = "src"\n')
        self.assertIn("standardize.paths", str(caught.exception))

    def test_load_config_accepts_test_project_build_dir_outside_paths(self):
        """构建目录不是任何源码目录时仍按原语义接受。"""
        self._make_tests_dir(cmake=True, pro=False)
        (self.root / "src").mkdir()
        cfg = self._load(
            "[standardize]\npaths = [\"src\"]\n"
            "[test_project]\n"
            'source_dir = "tests"\n'
            'build_dir = "build/tests"\n')
        self.assertEqual(str(self.root / "build" / "tests"),
                         cfg["test_project"]["build_dir"])

    def test_load_config_rejects_test_project_build_dir_outside_root(self):
        self._make_tests_dir()
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n[test_project]\n"
                'source_dir = "tests"\n'
                'build_dir = "../outside"\n')

    def test_load_config_rejects_test_project_project_file_outside_root(self):
        self._make_tests_dir()
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        outside_lists = os.path.join(outside, "CMakeLists.txt")
        with open(outside_lists, "w", encoding="utf-8") as stream:
            stream.write("project(t)\n")
        with self.assertRaises(ConfigError):
            self._load(
                "[standardize]\n[test_project]\n"
                'build_system = "cmake"\n'
                'source_dir = "tests"\n'
                'project_file = "' + outside_lists + '"\n')

    def test_load_config_accepts_existing_project_file(self):
        (self.root / "app.pro").write_text("SOURCES += a.cpp\n",
                                           encoding="utf-8")
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\nproject_file = "app.pro"\n',
                        encoding="utf-8")
        cfg = config.load_config(str(path))
        self.assertEqual(cfg["project_file"], str(self.root / "app.pro"))

    def test_load_config_requires_existing_paths_by_default(self):
        path = self.root / "standardize.toml"
        path.write_text('[standardize]\npaths = ["missing"]\n',
                        encoding="utf-8")
        with self.assertRaises(ConfigError):
            config.load_config(str(path))

    def test_load_extensions_defaults_to_empty(self):
        cfg = config.load_config(None)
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
        # 外部命令扩展没有 kind/options 这类内置扩展字段。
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


    def test_load_rejects_tidy_fix_argument(self):
        """R3S-1：--fix* 会原地改写源码，必须配置期拒绝。"""
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\ntidy_extra_args = ["--fix"]\n')
        message = str(caught.exception)
        self.assertIn("write-back", message)
        self.assertIn("--fix", message)

    def test_load_rejects_tidy_export_fixes_argument(self):
        """R3S-1：--export-fixes=... 会顶掉工具自己的导出文件。"""
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\n'
                       'tidy_extra_args = ["--export-fixes=/tmp/x.yaml"]\n')
        self.assertIn("write-back", str(caught.exception))
        # 其它写回变体同样拒绝。
        for argument in ("--fix-errors", "--fix-notes", "-fix",
                         "--export-fixes", "-export-fixes"):
            with self.subTest(argument=argument):
                with self.assertRaises(ConfigError):
                    self._load(
                        '[standardize]\ntidy_extra_args = ["{0}"]\n'.format(
                            argument))

    def test_load_allows_read_only_tidy_extra_arguments(self):
        """R3S-1：只读参数（header-filter/extra-arg）必须放行。"""
        cfg = self._load(
            '[standardize]\ntidy_extra_args = ["--header-filter=.*", '
            '"--extra-arg=-std=c++17"]\n')
        self.assertEqual(cfg["tidy_extra_args"],
                         ["--header-filter=.*", "--extra-arg=-std=c++17"])

    def test_load_rejects_stage_dir_overlapping_source_paths(self):
        """R3S-2：stage_dir 不得等于/包含被处理路径（清空会删源码）。"""
        (self.root / "src").mkdir()
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\npaths = ["src"]\nstage_dir = "src"\n')
        message = str(caught.exception)
        self.assertIn("stage_dir", message)
        self.assertIn("processed path", message)
        self.assertTrue((self.root / "src").is_dir())

    def test_load_rejects_stage_dir_overlapping_build_dir(self):
        """R3S-2：stage_dir 与 build_dir 相同或在彼此之内都拒绝。"""
        for scale in ({"build_dir": "build", "stage_dir": "build"},
                      {"build_dir": "build/out", "stage_dir": "build"},
                      {"build_dir": "build", "stage_dir": "build/out"}):
            with self.subTest(**scale):
                with self.assertRaises(ConfigError) as caught:
                    self._load(
                        '[standardize]\nbuild_dir = "{0}"\n'
                        'stage_dir = "{1}"\n'.format(
                            scale["build_dir"], scale["stage_dir"]))
                self.assertIn("build_dir", str(caught.exception))

    def test_load_allows_default_stage_dir_inside_project_root(self):
        """R3S-2：default paths=["."]、stage_dir=".standardize" 仍合法。"""
        cfg = config.load_config(None)
        self.assertEqual(cfg["paths"], [str(self.root)])
        self.assertEqual(cfg["stage_dir"], str(self.root / ".standardize"))

    def test_load_rejects_diff_overwriting_existing_source_file(self):
        """R3S-3：diff 指向已有源码文件时拒绝，不得截断源码。"""
        (self.root / "src").mkdir()
        source = self.root / "src" / "main.cpp"
        source.write_text("int main() { return 0; }\n", encoding="utf-8")
        with self.assertRaises(ConfigError) as caught:
            self._load(
                '[standardize]\npaths = ["src"]\ndiff = "src/main.cpp"\n')
        self.assertIn("must not overwrite", str(caught.exception))
        self.assertEqual(source.read_text(encoding="utf-8"),
                         "int main() { return 0; }\n")

    def test_load_rejects_diff_overwriting_existing_project_files(self):
        """H1：后缀黑名单挡不住 CMakeLists.txt/README.md/无后缀项目文件。

        旧实现只拦源码/配置后缀，``.txt``/``.md``/无后缀的既有文件会被当成
        报告路径直接截断；新策略要求内容可识别为上一次的 diff。
        """
        for name, text in (
                ("CMakeLists.txt",
                 "cmake_minimum_required(VERSION 3.20)\nproject(demo)\n"),
                ("README.md", "# demo\n\nnotes\n"),
                (".gitignore", "build/\n"),
                ("notes", "user notes\n"),
                ("changes.txt", "old report\n")):
            with self.subTest(name=name):
                target = self.root / name
                target.write_text(text, encoding="utf-8")
                with self.assertRaises(ConfigError) as caught:
                    self._load(
                        '[standardize]\ndiff = "{0}"\n'.format(name))
                self.assertIn("must not overwrite", str(caught.exception))
                self.assertEqual(target.read_text(encoding="utf-8"), text)

    def test_load_allows_overwriting_previous_diff_file(self):
        """R3S-3：正常重跑覆盖上一次的 diff 报告不受影响。"""
        previous = self.root / "standardize.diff"
        previous.write_text(
            "--- a/src/main.cpp\n"
            "+++ b/src/main.cpp\n"
            "@@ -1 +1 @@\n"
            "-int main(){ return 0; }\n"
            "+int main() { return 0; }\n",
            encoding="utf-8")
        cfg = self._load('[standardize]\ndiff = "standardize.diff"\n')
        self.assertEqual(cfg["diff"], str(previous))

    def test_load_allows_overwriting_empty_diff_file(self):
        """没有改动时写出的空 diff 仍可覆盖（空文件没有数据损失）。"""
        previous = self.root / "changes.txt"
        previous.write_text("", encoding="utf-8")
        cfg = self._load('[standardize]\ndiff = "changes.txt"\n')
        self.assertEqual(cfg["diff"], str(previous))

    def test_load_rejects_diff_outside_project_root(self):
        """diff 是工具输出，与 audit 报告一致：realpath 后必须在项目根内。"""
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\ndiff = "../outside.diff"\n')
        self.assertIn("inside project root", str(caught.exception))

    def test_load_rejects_diff_symlink_pointing_at_source_file(self):
        """H1：diff 是符号链接时按链接目标审查，不能借链接截断源码。"""
        (self.root / "src").mkdir()
        source = self.root / "src" / "main.cpp"
        original = "int main() { return 0; }\n"
        source.write_text(original, encoding="utf-8")
        if not _try_symlink(source, self.root / "out.diff"):
            self.skipTest("symlink is not supported on this platform")
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\ndiff = "out.diff"\n')
        self.assertIn("must not overwrite", str(caught.exception))
        self.assertEqual(source.read_text(encoding="utf-8"), original)

    def test_load_rejects_diff_symlink_escaping_project_root(self):
        """H1：项目内指向根外的符号链接必须按 realpath 拒绝。"""
        outside = self.root.parent / (self.root.name + "-outside.diff")
        self.addCleanup(_remove_if_exists, outside)
        if not _try_symlink(outside, self.root / "out.diff"):
            self.skipTest("symlink is not supported on this platform")
        with self.assertRaises(ConfigError) as caught:
            self._load('[standardize]\ndiff = "out.diff"\n')
        self.assertIn("inside project root", str(caught.exception))
        self.assertFalse(outside.exists())


class TestConfigExtends(unittest.TestCase):
    """standardize.toml 的 extends 配置继承。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_cwd = os.getcwd()
        os.chdir(str(self.root))

    def tearDown(self):
        os.chdir(self._old_cwd)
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
        return config.load_config(str(config_path))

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


if __name__ == "__main__":
    unittest.main()
