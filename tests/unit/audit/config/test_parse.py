# -*- coding: utf-8 -*-
"""``cxx_tools.audit.config.parse`` 的单元测试。"""

import sys
import tempfile
import unittest
from pathlib import Path

from cxx_tools.audit.config.parse import load_config
from cxx_tools.common.errors import ConfigError
from tests.support.audit.project import load_config_text, prepare_project, write_text
from tests.support.audit.project import temp_project

BASE = '[project]\nname = "demo"\nroot = "."\nbuild_system = "cmake"\n'
def _disable_checks():
    """返回把可选检查都关掉的配置片段。"""
    return ("[tidy]\nenabled = false\n[cpd]\nenabled = false\n"
            "[asan]\nenabled = false\n[valgrind]\nenabled = false\n")

class TestParse(unittest.TestCase):
    """TOML 配置解析与格式/范围校验。"""

    def test_load_config_missing_file_raises_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config(Path(tmp) / "missing.toml")

    def test_load_config_unknown_key_raises_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp),
                                 BASE + "[tidy]\ncheck = true\n")

    def test_load_config_unknown_table_raises_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp),
                                 BASE + "[mystery]\nenabled = true\n")

    def test_load_config_bool_type_error_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp),
                                 BASE + '[tidy]\nenabled = "yes"\n')

    def test_load_config_jobs_zero_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + "[tidy]\njobs = 0\n")

    def test_load_config_min_tokens_zero_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + "[cpd]\nmin_tokens = 0\n")

    def test_load_config_unknown_compat_rule_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[compat]\nrules = ["typo"]\n')

    def test_load_config_empty_compat_rules_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + "[compat]\nrules = []\n")

    def test_load_config_tidy_defaults_to_common_bugs_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(Path(tmp), BASE)
        self.assertEqual(cfg.tidy.groups, {"common_bugs": True})

    def test_load_config_tidy_groups_override_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + "[tidy.groups]\nnull_pointer = true\n"
                "uninitialized = true\n")
        self.assertEqual(cfg.tidy.groups["null_pointer"], True)
        self.assertEqual(cfg.tidy.groups["uninitialized"], True)
        self.assertFalse(cfg.tidy.groups["common_bugs"])

    def test_load_config_tidy_rejects_unknown_group_and_bad_type(self):
        for body in (
                "[tidy.groups]\nnot_a_group = true\n",
                "[tidy.groups]\nnull_pointer = 1\n",
                "[tidy.groups]\nnull_pointer = true\n"
                "[tidy.groups.extra]\nx = true\n"):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConfigError):
                    load_config_text(Path(tmp), BASE + body)

    def test_load_config_tidy_rejects_no_enabled_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + "[tidy.groups]\ncommon_bugs = false\n")

    def test_load_config_tidy_rejects_check_override_extra_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + '[tidy]\nextra_args = ["--checks=*"]\n')

    def test_load_config_unknown_asan_check_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[asan]\nchecks = ["detect_leak"]\n')

    def test_load_config_ubsan_enabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(Path(tmp), BASE)
        self.assertTrue(cfg.ubsan.enabled)
        self.assertEqual(cfg.ubsan.checks, ["undefined"])
        self.assertEqual(cfg.ubsan.build_dir,
                         Path(tmp).resolve() / "build" / "ubsan")

    def test_load_config_ubsan_parses_and_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + "[ubsan]\nenabled = true\n"
                "checks = ['undefined', 'integer']\n"
                "targets = ['a', 'b']\n"
                "target_args = { b = ['probe'] }\n"
                "timeout_sec = 5\n")
        self.assertTrue(cfg.ubsan.enabled)
        self.assertEqual(cfg.ubsan.checks, ["undefined", "integer"])
        self.assertEqual(cfg.ubsan.targets, ["a", "b"])
        self.assertEqual(cfg.ubsan.target_args, {"b": ["probe"]})
        self.assertEqual(cfg.ubsan.timeout_sec, 5)
        self.assertEqual(cfg.ubsan.report.name, "ubsan.txt")

    def test_load_config_unknown_ubsan_check_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[ubsan]\nchecks = ["typo"]\n')

    def test_load_config_empty_ubsan_checks_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + "[ubsan]\nchecks = []\n")

    def test_load_config_ubsan_rejects_log_path_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + "[ubsan]\noptions = { log_path = 'elsewhere' }\n")

    def test_load_config_ubsan_multi_target_qmake_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            with self.assertRaises(ConfigError):
                load_config_text(
                    root,
                    '[project]\nname = "demo"\nbuild_system = "qmake"\n'
                    "[ubsan]\ntargets = ['a', 'b']\n")

    def test_load_config_detects_cmake_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_project(Path(tmp))
            cfg = load_config_text(root, '[project]\nname = "demo"\n')
        self.assertEqual(cfg.project.build_system, "cmake")

    def test_load_config_detects_qmake_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, '[project]\nname = "demo"\n')
        self.assertEqual(cfg.project.build_system, "qmake")
        self.assertEqual(cfg.project.project_file, "demo.pro")

    def test_load_config_prefers_cmake_when_both_entries_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "CMakeLists.txt", "project(demo CXX)\n")
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, '[project]\nname = "demo"\n')
        self.assertEqual(cfg.project.build_system, "cmake")

    def test_load_config_multi_target_parses(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp), BASE + "[asan]\ntargets = ['a', 'b']\n")
        self.assertEqual(cfg.asan.targets, ["a", "b"])

    def test_load_config_target_args_parses(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + "[asan]\ntargets = ['a', 'b']\n"
                "target_args = { b = ['probe'] }\n")
        self.assertEqual(cfg.asan.target_args, {"b": ["probe"]})

    def test_load_config_target_args_unknown_target_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + "[asan]\ntargets = ['a']\n"
                    "target_args = { b = ['probe'] }\n")

    def test_load_config_duplicate_targets_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + "[asan]\ntargets = ['a', 'a']\n")

    def test_load_config_multi_target_with_output_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    BASE + "[asan]\ntargets = ['a', 'b']\n"
                    "output = 'build/a'\n")

    def test_load_config_qmake_multi_target_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            with self.assertRaises(ConfigError):
                load_config_text(
                    root,
                    '[project]\nname = "demo"\nbuild_system = "qmake"\n'
                    "[asan]\ntargets = ['a', 'b']\n")

    def test_load_config_reports_dir_sets_default_report_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + "[reports]\ndir = 'out'\n" + _disable_checks())
        self.assertEqual(cfg.compat.report, cfg.reports.dir / "compat.txt")
        self.assertEqual(cfg.tidy.report, cfg.reports.dir / "clang-tidy.txt")
        self.assertEqual(cfg.cpd.report, cfg.reports.dir / "cpd.txt")
        self.assertEqual(cfg.ubsan.report, cfg.reports.dir / "ubsan.txt")

    def test_load_config_explicit_report_overrides_reports_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + "[reports]\ndir = 'out'\n"
                "[compat]\nreport = 'custom/compat.txt'\n")
        self.assertEqual(cfg.compat.report,
                         cfg.path.parent / "custom/compat.txt")

    def test_load_config_tools_make_default_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = load_config_text(root, BASE)
            self.assertEqual(cfg.tools.make, "make")
            cfg = load_config_text(
                root, BASE + "[tools]\nmake = 'mingw32-make'\n")
        self.assertEqual(cfg.tools.make, "mingw32-make")

    def test_load_config_tools_make_rejects_bad_values(self):
        for body in ("[tools]\nmake = 1\n", "[tools]\nmake = ''\n",
                     "[tools]\ncc = 'gcc'\n"):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConfigError):
                    load_config_text(Path(tmp), BASE + body)

    def test_load_config_qmake_without_pro_file_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp),
                    '[project]\nname = "demo"\nbuild_system = "qmake"\n')

    def test_load_config_project_configure_args_parses(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + 'configure_args = ["-after", '
                '"CONFIG-=precompile_header"]\n')
        self.assertEqual(cfg.project.configure_args,
                         ["-after", "CONFIG-=precompile_header"])

    def test_load_config_project_configure_args_rejects_bad_values(self):
        for body in ('configure_args = "-after"\n',
                     'configure_args = [""]\n',
                     'configure_args = '
                     '["-DCMAKE_EXPORT_COMPILE_COMMANDS=OFF"]\n'):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConfigError):
                    load_config_text(Path(tmp), BASE + body)

    def test_load_config_tidy_db_stale_policy_default_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(Path(tmp), BASE)
            self.assertEqual(cfg.tidy.db_stale_policy, "warn")
            cfg = load_config_text(
                Path(tmp), BASE + '[tidy]\ndb_stale_policy = "regenerate"\n')
        self.assertEqual(cfg.tidy.db_stale_policy, "regenerate")

    def test_load_config_tidy_db_stale_policy_rejects_unknown_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[tidy]\ndb_stale_policy = "always"\n')

    def test_load_config_clang_tidy_string_becomes_single_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp), BASE + '[tidy]\nclang_tidy = "clang-tidy-18"\n')
        self.assertEqual(cfg.tidy.clang_tidy, ["clang-tidy-18"])

    def test_load_config_clang_tidy_candidate_list_keeps_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + '[tidy]\n'
                'clang_tidy = ["clang-tidy-17", "clang-tidy"]\n')
        self.assertEqual(cfg.tidy.clang_tidy,
                         ["clang-tidy-17", "clang-tidy"])

    def test_load_config_clang_tidy_rejects_empty_and_invalid_values(self):
        for body in ('clang_tidy = ""\n',
                     "clang_tidy = []\n",
                     "clang_tidy = [1]\n",
                     'clang_tidy = ["clang-tidy", ""]\n'):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConfigError):
                    load_config_text(Path(tmp), BASE + "[tidy]\n" + body)

    def test_load_config_accepts_utf8_bom(self):
        # Windows 编辑器常给 TOML 加 BOM；load_file 用 utf-8-sig 读取。
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.toml"
            path.write_bytes(b"\xef\xbb\xbf" + BASE.encode("utf-8"))
            cfg = load_config(path)
        self.assertEqual(cfg.project.name, "demo")

    def test_load_config_invalid_toml_raises_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_text(Path(tmp) / "audit.toml",
                              "not valid toml = [\n")
            with self.assertRaises(ConfigError):
                load_config(path)

if __name__ == "__main__":
    unittest.main()

class TestConfigTomlStrictness(unittest.TestCase):
    """重复表头等非法 TOML 不能被静默合并。"""

    def test_duplicate_table_header_raises(self):
        with temp_project() as root:
            with self.assertRaises(ConfigError) as ctx:
                load_config_text(
                    root,
                    '[project]\nname = "demo"\nroot = "."\n'
                    '[tidy]\nenabled = true\n'
                    '[tidy]\nenabled = false\n')
            self.assertIn("line 6", str(ctx.exception))


class TestCommonConfig(unittest.TestCase):

    """同目录 cxx_tools.toml 给缺失键提供默认值，显式配置优先。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "audit.toml"
        self.common_path = self.root / "cxx_tools.toml"

    def tearDown(self):
        self._tmp.cleanup()

    def _load(self, text=BASE):
        self.config_path.write_text(text, encoding="utf-8")
        return load_config(self.config_path)

    def _write_common(self, text):
        self.common_path.write_text(text, encoding="utf-8")

    def test_common_values_fill_missing_keys(self):
        """project/tools/tidy 的映射键从公共配置继承。"""
        self._write_common(
            'build_dir = "build/shared"\n'
            'qmake = "qmake-custom"\n'
            'make = "make-custom"\n'
            'cmake_args = ["-DCMAKE_BUILD_TYPE=Release"]\n'
            'clang_tidy = ["clang-tidy-18", "clang-tidy"]\n'
            'jobs = 6\n')
        cfg = self._load()
        self.assertEqual(self.root / "build" / "shared",
                         cfg.project.build_dir)
        self.assertEqual("qmake-custom", cfg.project.qmake)
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Release"],
                         cfg.project.configure_args)
        self.assertEqual("make-custom", cfg.tools.make)
        self.assertEqual(["clang-tidy-18", "clang-tidy"],
                         cfg.tidy.clang_tidy)
        self.assertEqual(6, cfg.tidy.jobs)

    def test_common_clang_tidy_string_is_one_candidate(self):
        """公共配置的 clang_tidy 字符串等价于单元素候选列表。"""
        self._write_common('clang_tidy = "clang-tidy-17"\n')
        self.assertEqual(["clang-tidy-17"], self._load().tidy.clang_tidy)

    def test_qmake_project_uses_common_qmake_args(self):
        """qmake 项目的 configure_args 取公共 qmake_args。"""
        (self.root / "app.pro").write_text(
            "SOURCES += main.cpp\n", encoding="utf-8")
        self._write_common(
            'cmake_args = ["-DCMAKE=1"]\n'
            'qmake_args = ["-after", "CONFIG-=precompile_header"]\n')
        cfg = self._load(
            '[project]\nname = "demo"\nroot = "."\n'
            'build_system = "qmake"\nproject_file = "app.pro"\n')
        self.assertEqual(["-after", "CONFIG-=precompile_header"],
                         cfg.project.configure_args)

    def test_explicit_keys_win_over_common(self):
        """工具配置显式写出的键优先于公共配置。"""
        self._write_common(
            'build_dir = "build/shared"\nqmake = "common-qmake"\n'
            'make = "common-make"\ncmake_args = ["-DCOMMON=1"]\n'
            'clang_tidy = "common-tidy"\njobs = 6\n')
        cfg = self._load(
            BASE +
            'build_dir = "build/mine"\n'
            'qmake = "mine-qmake"\n'
            'configure_args = ["-DMINE=1"]\n'
            '[tools]\nmake = "mine-make"\n'
            '[tidy]\nclang_tidy = "mine-tidy"\njobs = 2\n')
        self.assertEqual(self.root / "build" / "mine", cfg.project.build_dir)
        self.assertEqual("mine-qmake", cfg.project.qmake)
        self.assertEqual(["-DMINE=1"], cfg.project.configure_args)
        self.assertEqual("mine-make", cfg.tools.make)
        self.assertEqual(["mine-tidy"], cfg.tidy.clang_tidy)
        self.assertEqual(2, cfg.tidy.jobs)

    def test_common_absent_keeps_existing_defaults(self):
        """没有公共配置时默认值不变。"""
        cfg = self._load()
        self.assertEqual(self.root / "build" / "audit", cfg.project.build_dir)
        self.assertEqual("qmake", cfg.project.qmake)
        self.assertEqual([], cfg.project.configure_args)
        self.assertEqual("make", cfg.tools.make)
        self.assertEqual(["clang-tidy"], cfg.tidy.clang_tidy)
        self.assertEqual(4, cfg.tidy.jobs)

    def test_invalid_common_raises_with_path_and_key(self):
        """公共配置非法时报配置错误，信息含文件路径与键名。"""
        self._write_common("unknown_key = 1\n")
        with self.assertRaises(ConfigError) as caught:
            self._load()
        message = str(caught.exception)
        self.assertIn("unknown_key", message)
        self.assertIn(str(self.common_path), message)
