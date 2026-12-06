# -*- coding: utf-8 -*-
"""``cxx_tools.audit.config.parse`` 的单元测试。"""

import tempfile
import unittest
from pathlib import Path

from cxx_tools.audit.config.parse import load_config
from cxx_tools.common.errors import ConfigError
from tests.support.audit.project import load_config_text, prepare_project, write_text
from tests.support.audit.project import temp_project

BASE = '[project]\nname = "demo"\nroot = "."\nbuild_system = "cmake"\n'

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
                                 BASE + "[mystery]\n")

    def test_load_config_jobs_zero_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + "[project]\njobs = 0\n")

    def test_timeout_sec_is_parsed(self):
        with temp_project() as root:
            cfg = load_config_text(Path(root), BASE + "timeout_sec = 90\n")
        self.assertEqual(cfg.project.timeout_sec, 90)

    def test_timeout_sec_zero_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + "timeout_sec = 0\n")

    def test_timeout_sec_must_be_integer(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + 'timeout_sec = "fast"\n')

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

    def test_load_config_tidy_rejects_fix_extra_args(self):
        # tidy 是只读检查：--fix 系参数会让 clang-tidy 原地改写项目源码。
        for argument in ("--fix", "--fix-errors", "--fix-notes",
                         "-fix-errors", "--export-fixes=f.yaml"):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConfigError) as raised:
                    load_config_text(
                        Path(tmp),
                        BASE + '[tidy]\nextra_args = ["{0}"]\n'.format(
                            argument))
                self.assertIn("write-back", str(raised.exception))

    def test_load_config_unknown_asan_check_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(
                    Path(tmp), BASE + '[asan]\nchecks = ["detect_leak"]\n')

    def test_load_config_ubsan_enabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(Path(tmp), BASE)
        self.assertEqual(cfg.ubsan.checks, ["undefined"])
        self.assertEqual(cfg.ubsan.build_dir,
                         Path(tmp).resolve() / "build" / "ubsan")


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







    def test_load_config_resolves_paths_from_project_root(self):
        """除 project.root 外，路径不以配置文件目录为基准。"""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            write_text(project / "CMakeLists.txt", "project(demo CXX)\n")
            config_dir = project / "configs"
            path = write_text(
                config_dir / "audit.toml",
                '[project]\nname = "demo"\nroot = ".."\n'
                'build_system = "cmake"\nbuild_dir = "build/audit"\n'
                '[asan]\nbuild_dir = "build/asan"\n'
                '[reports]\ndir = "reports"\n')
            cfg = load_config(path)
        self.assertEqual(project / "build" / "audit", cfg.project.build_dir)
        self.assertEqual(project / "build" / "asan", cfg.asan.build_dir)
        self.assertEqual(project / "reports", cfg.reports.dir)

    def test_load_config_reports_dir_sets_default_report_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + "[reports]\ndir = 'out'\n")
        self.assertEqual(cfg.compat.report, cfg.reports.dir / "compat.txt")
        self.assertEqual(cfg.tidy.report, cfg.reports.dir / "clang-tidy.txt")
        self.assertEqual(cfg.cpd.report, cfg.reports.dir / "cpd.txt")

    def test_load_config_explicit_report_overrides_reports_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp),
                BASE + "[reports]\ndir = 'out'\n"
                "[compat]\nreport = 'custom/compat.txt'\n")
        self.assertEqual(cfg.compat.report,
                         cfg.config_path.parent / "custom/compat.txt")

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
        # Windows 编辑器常给 TOML 加 BOM；common.config.load_toml 用
        # utf-8-sig 解码。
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
    def test_load_config_rejects_run_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config_text(Path(tmp), BASE + "[run]\ntimeout_sec = 1\n")

    def test_load_config_rejects_runtime_keys_in_build_sections(self):
        for body in ("[asan]\ntargets = ['a']\n",
                     "[asan]\nchecks = ['detect_leaks']\n",
                     "[ubsan]\noptions = { log_path = 'x' }\n",
                     "[debug]\ntool = 'memcheck'\n"):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConfigError):
                    load_config_text(Path(tmp), BASE + body)


class TestConfigTomlStrictness(unittest.TestCase):
    """重复表头等非法 TOML 不能被静默合并。"""

    def test_duplicate_table_header_raises(self):
        with temp_project() as root:
            with self.assertRaises(ConfigError) as ctx:
                load_config_text(
                    root,
                    '[project]\nname = "demo"\nroot = "."\n'
                    '[tidy]\n'
                    '[tidy]\n')
            self.assertIn("invalid TOML in", str(ctx.exception))
            self.assertIn("line 5", str(ctx.exception))


class TestBuildSectionCommonOptions(unittest.TestCase):
    """[asan]/[ubsan]/[debug] 共有的 build_dir/output/compiler/cxxflags 解析。"""

    COMMON = """
[asan]
build_dir = "build/a"
output = "out/asan-bin"
compiler = "g++"
cxxflags = ["-g", "-O1"]
ldflags = ["-lfoo"]

[ubsan]
build_dir = "build/u"
output = "out/ubsan-bin"
compiler = "g++"
cxxflags = ["-O2"]
ldflags = ["-lbar"]

[debug]
build_dir = "build/d"
output = "out/debug-bin"
compiler = "clang++"
cxxflags = ["-g3"]
"""

    def test_common_options_are_parsed_the_same_way(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE + self.COMMON)
        for spec, build_dir, output, compiler, flag in (
                (cfg.asan, "build/a", "out/asan-bin", "g++", "-O1"),
                (cfg.ubsan, "build/u", "out/ubsan-bin", "g++", "-O2"),
                (cfg.debug, "build/d", "out/debug-bin", "clang++", "-g3")):
            self.assertEqual(spec.build_dir, (root / build_dir).resolve())
            self.assertEqual(spec.output, (root / output).resolve())
            self.assertEqual(spec.compiler, compiler)
            self.assertIn(flag, spec.cxxflags)
        self.assertEqual(cfg.asan.ldflags, ["-lfoo"])
        self.assertEqual(cfg.ubsan.ldflags, ["-lbar"])

    def test_defaults_are_still_distinct_per_variant(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, BASE + "[asan]\n[ubsan]\n[debug]\n")
        self.assertEqual(cfg.asan.build_dir, (root / "build/asan").resolve())
        self.assertEqual(cfg.ubsan.build_dir, (root / "build/ubsan").resolve())
        self.assertEqual(cfg.debug.build_dir, (root / "build/debug").resolve())
        self.assertIsNone(cfg.asan.output)
        self.assertIsNone(cfg.debug.output)

    def test_empty_build_dir_is_rejected_for_every_variant(self):
        for section in ("asan", "ubsan", "debug"):
            with temp_project() as root:
                with self.assertRaises(ConfigError):
                    load_config_text(
                        root, BASE + '[{0}]\nbuild_dir = ""\n'.format(section))

    def test_section_specific_keys_are_not_shared(self):
        for body in ('[debug]\nldflags = ["-lfoo"]\n',
                     '[debug]\nchecks = ["undefined"]\n',
                     '[asan]\nchecks = ["undefined"]\n'):
            with temp_project() as root:
                with self.assertRaises(ConfigError):
                    load_config_text(root, BASE + body)


if __name__ == "__main__":
    unittest.main()
