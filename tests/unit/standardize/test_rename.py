# -*- coding: utf-8 -*-
"""standardize.rename 的单元测试。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.common.errors import ConfigError
from cxx_tools.common.pathmatch import ExcludeMatcher
from cxx_tools.standardize import config
from cxx_tools.standardize.rename import (database, derived, edits,
                                           export, scope, verify)
from cxx_tools.standardize.errors import StandardizeError


class RenameTestCase(unittest.TestCase):
    """提供临时项目根与作用域构造工具。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self._old_cwd = os.getcwd()
        os.chdir(str(self.root))

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def _write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)

    def _scope(self, files, exclude=(), database=None):
        matcher = ExcludeMatcher(str(self.root), list(exclude),
                                 component_names=True)
        return scope.Scope(
            str(self.root), [str(self.root / "src" / "a.cpp")],
            {os.path.realpath(str(self.root / item)) for item in files},
            "^(" + str(self.root).replace("\\", "\\\\") + ")", [],
            set(), matcher, [], database=database)

    def _reader(self, contents):
        """构造按绝对路径查内容的读取器。"""
        cache = {}
        absolute = {}
        for name, text in contents.items():
            key = os.path.realpath(str(self.root / name))
            absolute[key] = text.encode("utf-8")

        def read(path):
            key = os.path.realpath(os.path.abspath(path))
            if key not in cache:
                cache[key] = absolute[key]
            return cache[key]

        return read


class TestRenameConfig(RenameTestCase):
    """rename_swaps / rename_compile 的配置解析。"""

    def _load(self, text):
        path = self.root / "standardize.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def test_swaps_and_compile_are_parsed(self):
        cfg = self._load(
            '[standardize]\n'
            'rename_swaps = [["Member", "m_", "t_"], ["LocalVariable", "v_", ""]]\n'
            'rename_compile = ["cmake", "--build", "build"]\n')
        self.assertEqual(
            cfg["rename_swaps"],
            [("Member", "m_", "t_"), ("LocalVariable", "v_", "")])
        self.assertEqual(cfg["rename_compile"], ["cmake", "--build", "build"])

    def test_defaults_are_empty(self):
        cfg = self._load("[standardize]\n")
        self.assertEqual(cfg["rename_swaps"], [])
        self.assertEqual(cfg["rename_compile"], [])

    def test_swaps_must_be_triples(self):
        with self.assertRaises(ConfigError):
            self._load('[standardize]\nrename_swaps = [["Member", "m_"]]\n')

    def test_swaps_entries_must_be_strings(self):
        with self.assertRaises(ConfigError):
            self._load('[standardize]\nrename_swaps = [["Member", 1, "t_"]]\n')

    def test_duplicate_kind_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load(
                '[standardize]\nrename_swaps = [["Member", "m_", "t_"], '
                '["Member", "s_", "t_"]]\n')

    def test_identical_prefixes_are_rejected(self):
        with self.assertRaises(ConfigError):
            self._load('[standardize]\nrename_swaps = [["Member", "m_", "m_"]]\n')

    def test_reserved_marker_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load(
                '[standardize]\nrename_swaps = [["Member", "m_", "__cxx_rn_"]]\n')

    def test_invalid_kind_name_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load('[standardize]\nrename_swaps = [["member", "m_", "t_"]]\n')


class TestDerivedConfig(RenameTestCase):
    """派生 clang-tidy 配置的行级覆盖。"""

    _DUMP = (
        "---\n"
        "Checks:          '-*,readability-identifier-naming'\n"
        "CheckOptions:\n"
        "  readability-identifier-naming.MemberPrefix: t_\n"
        "  readability-identifier-naming.MemberCase: lower_case\n"
        "  readability-identifier-naming.LocalVariablePrefix: ''\n")

    def test_marker_for_embeds_kind(self):
        self.assertEqual(derived.marker_for("Member"), "__cxx_rn_Member_")

    def test_patch_replaces_existing_option(self):
        patched = derived.patch_prefixes(self._DUMP, ["Member"])
        self.assertIn("readability-identifier-naming.MemberPrefix: "
                      "'__cxx_rn_Member_'", patched)
        self.assertIn("MemberCase: lower_case", patched)

    def test_patch_replaces_empty_prefix(self):
        patched = derived.patch_prefixes(self._DUMP, ["LocalVariable"])
        self.assertIn("LocalVariablePrefix: '__cxx_rn_LocalVariable_'", patched)

    def test_patch_inserts_missing_option(self):
        patched = derived.patch_prefixes(self._DUMP, ["Parameter"])
        lines = patched.splitlines()
        index = lines.index("CheckOptions:")
        self.assertIn("ParameterPrefix", lines[index + 1])
        self.assertIn("'__cxx_rn_Parameter_'", lines[index + 1])

    def test_patch_without_check_options_raises(self):
        with self.assertRaises(StandardizeError):
            derived.patch_prefixes("Checks: '-*'\n", ["Member"])


class TestParseFixes(RenameTestCase):
    """fix YAML 的行级解析。"""

    _YAML = (
        "---\n"
        "MainSourceFile:  '/p/src/a.cpp'\n"
        "Diagnostics:\n"
        "  - DiagnosticName:  clang-tidy-config\n"
        "    DiagnosticMessage:\n"
        "      Message:         'invalid identifier naming option ''Foo'''\n"
        "    Replacements:    []\n"
        "  - DiagnosticName:  readability-identifier-naming\n"
        "    DiagnosticMessage:\n"
        "      Message:         'invalid case style for member ''m_amount'''\n"
        "      FilePath:        '/p/include/a.h'\n"
        "      FileOffset:      20\n"
        "      Replacements:\n"
        "        - FilePath:        '/p/include/a.h'\n"
        "          Offset:          20\n"
        "          Length:          8\n"
        "          ReplacementText: __cxx_rn_Member_m_amount\n")

    def test_parses_naming_replacements_only(self):
        path = self._write("fixes.yaml", self._YAML)
        fixes = export.parse_fixes(path, "/p/src/a.cpp")
        self.assertEqual(len(fixes), 1)
        self.assertEqual(fixes[0].kind, "member")
        self.assertEqual(fixes[0].path, "/p/include/a.h")
        self.assertEqual(fixes[0].offset, 20)
        self.assertEqual(fixes[0].length, 8)
        self.assertEqual(fixes[0].text, "__cxx_rn_Member_m_amount")

    def test_unquoted_relative_file_path_is_accepted(self):
        # 真实 clang-tidy 对 main.cpp 这类相对路径不加单引号。
        path = self._write(
            "unquoted.yaml", self._YAML.replace("'/p/include/a.h'", "a.h"))
        fixes = export.parse_fixes(path, "/p/src/a.cpp")
        self.assertEqual(fixes[0].path, "a.h")

    def test_missing_file_returns_empty(self):
        self.assertEqual(
            export.parse_fixes(str(self.root / "absent.yaml"), "tu"), [])

    def test_block_scalar_is_rejected(self):
        text = self._YAML.replace(
            "ReplacementText: __cxx_rn_Member_m_amount", "ReplacementText: |")
        path = self._write("block.yaml", text)
        with self.assertRaises(StandardizeError):
            export.parse_fixes(path, "/p/src/a.cpp")


class TestFinalName(unittest.TestCase):
    """替换文本到终名的三分支规则。"""

    _SWAPS = [("Member", "m_", "t_"), ("LocalVariable", "v_", "")]

    def test_swap_prefix(self):
        self.assertEqual(
            edits.final_name("__cxx_rn_Member_m_amount", self._SWAPS),
            "t_amount")

    def test_remove_prefix(self):
        self.assertEqual(
            edits.final_name("__cxx_rn_LocalVariable_v_extra", self._SWAPS),
            "extra")

    def test_bare_name_gets_target_prefix(self):
        self.assertEqual(
            edits.final_name("__cxx_rn_Member_count", self._SWAPS), "t_count")

    def test_already_prefixed_name_is_stable(self):
        self.assertEqual(
            edits.final_name("__cxx_rn_Member_t_amount", self._SWAPS),
            "t_amount")

    def test_empty_old_prefix_is_idempotent(self):
        swaps = [("MacroDefinition", "", "PRJ_")]
        self.assertEqual(
            edits.final_name("__cxx_rn_MacroDefinition_LOG_ERROR", swaps),
            "PRJ_LOG_ERROR")
        self.assertEqual(
            edits.final_name("__cxx_rn_MacroDefinition_PRJ_LOG_ERROR", swaps),
            "PRJ_LOG_ERROR")

    def test_prefix_free_kind_is_untouched(self):
        self.assertEqual(edits.final_name("MY_LIMIT", self._SWAPS), "MY_LIMIT")

    def test_unknown_marker_raises(self):
        with self.assertRaises(StandardizeError):
            edits.final_name("__cxx_rn_Member_m_x", [])


class TestBuildPlan(RenameTestCase):
    """合并、去重、冲突与越界判定。"""

    _SWAPS = [("Member", "m_", "t_")]

    def _fix(self, path, offset, length, text, kind="member", tu="tu",
             group=0):
        return export.RawFix(kind, path, offset, length, text, tu, group)

    def test_duplicate_replacements_are_merged(self):
        path = self._write("include/a.h", "int m_amount;\n")
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"include/a.h": "int m_amount;\n"})
        plan = edits.build_plan(
            [self._fix(path, 4, 8, "__cxx_rn_Member_m_amount"),
             self._fix(path, 4, 8, "__cxx_rn_Member_m_amount")],
            scope_obj, reader, self._SWAPS)
        self.assertEqual(plan.total, 1)
        self.assertEqual(plan.edits[os.path.realpath(path)][0].text, "t_amount")

    def test_conflicting_replacements_raise(self):
        path = self._write("include/a.h", "int m_amount;\n")
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"include/a.h": "int m_amount;\n"})
        with self.assertRaises(StandardizeError):
            edits.build_plan(
                [self._fix(path, 4, 8, "__cxx_rn_Member_m_amount"),
                 self._fix(path, 4, 8, "__cxx_rn_Member_other")],
                scope_obj, reader, self._SWAPS)

    def test_noop_rename_is_dropped(self):
        path = self._write("include/a.h", "int t_amount;\n")
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"include/a.h": "int t_amount;\n"})
        plan = edits.build_plan(
            [self._fix(path, 4, 8, "__cxx_rn_Member_t_amount")],
            scope_obj, reader, self._SWAPS)
        self.assertEqual(plan.total, 0)

    def test_overlapping_replacements_raise(self):
        path = self._write("include/a.h", "int m_amount;\n")
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"include/a.h": "int m_amount;\n"})
        with self.assertRaises(StandardizeError):
            edits.build_plan(
                [self._fix(path, 4, 8, "__cxx_rn_Member_m_amount"),
                 self._fix(path, 6, 8, "__cxx_rn_Member_m_amount")],
                scope_obj, reader, self._SWAPS)

    def test_excluded_file_is_skipped_with_warning(self):
        path = self._write("third_party/a.h", "int m_amount;\n")
        scope_obj = self._scope(["include/a.h"], exclude=["third_party"])
        reader = self._reader({"third_party/a.h": "int m_amount;\n"})
        plan = edits.build_plan(
            [self._fix(path, 4, 8, "__cxx_rn_Member_m_amount")],
            scope_obj, reader, self._SWAPS)
        self.assertEqual(plan.total, 0)
        self.assertEqual(len(plan.warnings), 1)

    def test_relative_fix_path_uses_tu_directory(self):
        source = self._write("src/a.cpp", "int m_amount;\n")
        build = self.root / "build"
        build.mkdir()
        scope_obj = self._scope(["src/a.cpp"], database=str(self.root / "db"))
        scope_obj.tu_directories[os.path.realpath(source)] = str(build)
        reader = self._reader({"src/a.cpp": "int m_amount;\n"})
        plan = edits.build_plan(
            [self._fix("../src/a.cpp", 4, 8, "__cxx_rn_Member_m_amount")],
            scope_obj, reader, self._SWAPS)
        self.assertEqual(plan.total, 1)
        self.assertIn(os.path.realpath(source), plan.edits)

    def test_relative_fix_path_is_resolved_against_database(self):
        source = self._write("src/a.cpp", "int m_amount;\n")
        database = self.root / "build"
        database.mkdir()
        scope_obj = self._scope(["src/a.cpp"], database=str(database))
        reader = self._reader({"src/a.cpp": "int m_amount;\n"})
        plan = edits.build_plan(
            [self._fix("../src/a.cpp", 4, 8, "__cxx_rn_Member_m_amount")],
            scope_obj, reader, self._SWAPS)
        self.assertEqual(plan.total, 1)
        self.assertIn(os.path.realpath(source), plan.edits)

    def test_macro_plan_collects_macro_renames(self):
        source = self._write("include/a.h", "#define my_limit 10\n")
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"include/a.h": "#define my_limit 10\n"})
        offset = "#define ".encode("utf-8").__len__()
        plan = edits.build_plan(
            [self._fix(source, offset, 8,
                       "__cxx_rn_MacroDefinition_MY_LIMIT",
                       kind="macro definition")],
            scope_obj, reader,
            self._SWAPS + [("MacroDefinition", "TR_", "PRJ_")])
        self.assertEqual(plan.macro_renames, {"my_limit": "PRJ_MY_LIMIT"})

    def test_underscore_names_are_skipped(self):
        # clang-tidy 17 会把 _foo 改成 a_foo（下划线被当作前缀剥掉），
        # 与 v_foo 的终名冲突；这类符号整组跳过。
        source = self._write("include/a.h", "int _amount;\n")
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"include/a.h": "int _amount;\n"})
        plan = edits.build_plan(
            [self._fix(source, 4, 7, "__cxx_rn_Member_amount")],
            scope_obj, reader, self._SWAPS)
        self.assertEqual(plan.underscore, 1)
        self.assertEqual(plan.total, 0)
        self.assertEqual(plan.skipped_names, {"_amount"})

    def test_outside_group_is_dropped_as_a_whole(self):
        # 声明在工程外（如 ../external/x.h）的符号不能只改一半：整组丢弃。
        outside = self._write("other/a.h", "int m_amount;\n")
        inside = self._write("include/a.h", "int m_other;\n")
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"other/a.h": "int m_amount;\n",
                               "include/a.h": "int m_other;\n"})
        plan = edits.build_plan(
            [self._fix(outside, 4, 8, "__cxx_rn_Member_m_amount", group=0),
             self._fix(inside, 4, 8, "__cxx_rn_Member_m_other", group=0),
             self._fix(inside, 4, 8, "__cxx_rn_Member_m_other", group=1)],
            scope_obj, reader, self._SWAPS)
        self.assertEqual(plan.outside, 1)
        self.assertEqual(plan.total, 1)
        self.assertEqual(plan.edits[os.path.realpath(inside)][0].text,
                         "t_other")


class TestRender(RenameTestCase):
    """渲染：字节偏移与预处理残留。"""

    def test_utf8_byte_offsets(self):
        source = "// 中文注释\nint v_total = 1;\n"
        offset = source.encode("utf-8").index(b"v_total")
        original = source.encode("utf-8")
        rendered = edits.render(
            original, [edits.Edit(offset, 7, "total", "local variable")], {})
        self.assertIn(b"int total = 1;", rendered)
        self.assertIn("// 中文注释".encode("utf-8"), rendered)

    def test_macro_directive_is_rewritten(self):
        # 代码区的使用点由 clang-tidy 的 fix 负责，这里只验证预处理指令。
        source = ("#define my_limit 10\n#ifdef my_limit\n"
                  "int x = my_limit;\n#endif\n")
        rendered = edits.render(
            source.encode("utf-8"), [], {"my_limit": "MY_LIMIT"})
        self.assertEqual(
            rendered.decode("utf-8"),
            "#define MY_LIMIT 10\n#ifdef MY_LIMIT\n"
            "int x = my_limit;\n#endif\n")

    def test_macro_use_tokens_are_renamed_but_strings_kept(self):
        # 头文件里定义的宏常在别的 TU 里只报定义、不给使用点 fix-it：
        # 宏是 token 级替换，按 token 扫一遍代码区。
        source = ("int a = HOTDATA.field;\n"
                  "const char *s = \"HOTDATA\";\n"
                  "// HOTDATA in comment\n"
                  "#ifdef HOTDATA\nint b = 1;\n#endif\n")
        rendered = edits.render(
            source.encode("utf-8"), [], {}, macro_renames={
                "HOTDATA": "PRJ_HOTDATA"})
        result = rendered.decode("utf-8")
        self.assertIn("int a = PRJ_HOTDATA.field;", result)
        self.assertIn('"HOTDATA"', result)
        self.assertIn("// HOTDATA in comment", result)
        self.assertIn("#ifdef PRJ_HOTDATA", result)

    def test_qt_property_arguments_are_not_renamed(self):
        # 工程里定义了 #define NOTIFY ... 时，不能把 Q_PROPERTY 的 NOTIFY
        # 关键字当成宏使用点改掉，否则 moc 解析失败。
        source = ("Q_PROPERTY(bool registered READ isRegistered WRITE "
                  "setRegistered NOTIFY registeredChanged)\n"
                  "NOTIFY(_test);\n")
        rendered = edits.render(
            source.encode("utf-8"), [], {}, macro_renames={
                "NOTIFY": "PRJ_NOTIFY"})
        result = rendered.decode("utf-8")
        self.assertIn("WRITE setRegistered NOTIFY registeredChanged", result)
        self.assertIn("PRJ_NOTIFY(_test);", result)

    def test_macro_body_identifiers_are_rewritten(self):
        # clang-tidy 无法把 fix-it 写进宏展开，宏体里的成员/函数名要补扫。
        source = ("#define LOG(msg) Logger::instance()->log_error(msg)\n"
                  "int main() { LOG(1); }\n")
        rendered = edits.render(
            source.encode("utf-8"), [], {"log_error": "logError"})
        self.assertIn("logError(msg)", rendered.decode("utf-8"))

    def test_macro_parameters_are_not_renamed(self):
        source = "#define WRAP(v_msg) emit v_msg;\n"
        rendered = edits.render(
            source.encode("utf-8"), [], {"v_msg": "a_msg"})
        self.assertEqual(rendered.decode("utf-8"), source)

    def test_include_lines_are_untouched(self):
        source = ("#include <QString>\n#include \"logger.h\"\n"
                  "#define A QString\n")
        rendered = edits.render(
            source.encode("utf-8"), [], {"QString": "Text"})
        self.assertIn("#include <QString>", rendered.decode("utf-8"))
        self.assertIn('#include "logger.h"', rendered.decode("utf-8"))
        self.assertIn("#define A Text", rendered.decode("utf-8"))

    def test_macro_continuation_lines_are_rewritten(self):
        source = ("#define LOG(msg) \\\n  Logger::instance()->log_error(msg)\n"
                  "int x;\n")
        rendered = edits.render(
            source.encode("utf-8"), [], {"log_error": "logError"})
        self.assertIn("logError(msg)", rendered.decode("utf-8"))
        self.assertIn("int x;", rendered.decode("utf-8"))

    def test_comments_and_strings_are_untouched(self):
        source = ('#define my_limit 10\n'
                  '// my_limit in a comment\n'
                  'const char* s = "my_limit";\n')
        rendered = edits.render(
            source.encode("utf-8"), [], {"my_limit": "MY_LIMIT"})
        self.assertIn("// my_limit in a comment", rendered.decode("utf-8"))
        self.assertIn('"my_limit"', rendered.decode("utf-8"))
        self.assertIn("#define MY_LIMIT", rendered.decode("utf-8"))

    def test_invalid_utf8_raises(self):
        with self.assertRaises(StandardizeError):
            edits.render(b"\xff\xfe", [], {"a": "b"})


class TestKindScopedPasses(unittest.TestCase):
    """按 kind 分轮的 helper：kind 归一与过滤。"""

    def test_kind_key_normalizes_message_and_option_names(self):
        from cxx_tools.standardize.rename import driver
        self.assertEqual(driver._kind_key("MacroDefinition"), "macro")
        self.assertEqual(driver._kind_key("macro"), "macro")
        self.assertEqual(driver._kind_key("static variable"), "staticvariable")
        self.assertEqual(driver._kind_key("StaticVariable"), "staticvariable")
        self.assertEqual(driver._kind_key("local variable"), "localvariable")
        self.assertEqual(driver._kind_key(None), "")

    def test_fixes_for_kind_filters_by_diagnostic_kind(self):
        from cxx_tools.standardize.rename import driver, export
        fixes = [
            export.RawFix("local variable", "a.cpp", 0, 3, "X_x", "a.cpp"),
            export.RawFix("member", "a.cpp", 4, 3, "Y_y", "a.cpp"),
        ]
        selected = driver._fixes_for_kind(fixes, "LocalVariable")
        self.assertEqual([item.kind for item in selected], ["local variable"])

    def test_incremental_backup_keeps_previous_entries(self):
        from cxx_tools.standardize.rename import driver
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"root": tmp, "stage_dir": os.path.join(tmp, ".stage")}
            first = os.path.join(tmp, "a.cpp")
            second = os.path.join(tmp, "b.cpp")
            driver._save_backup(cfg, {first: b"one"})
            driver._save_backup(cfg, {second: b"two"})
            with open(os.path.join(
                    cfg["stage_dir"], "rename-backup", "manifest.json"),
                    encoding="utf-8") as stream:
                manifest = json.load(stream)
            self.assertEqual(sorted(manifest), [first, second])
            self.assertEqual(
                opened(manifest[first]), b"one")
            self.assertEqual(
                opened(manifest[second]), b"two")
            self.assertFalse(os.path.exists(os.path.join(
                cfg["stage_dir"], "rename-backup", "manifest.json.tmp")))

    def test_write_changes_removes_temp_file_when_replace_fails(self):
        from cxx_tools.standardize.rename import driver
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.cpp")
            with open(path, "wb") as stream:
                stream.write(b"old")
            with mock.patch.object(
                    driver.os, "replace",
                    side_effect=OSError("disk full")):
                with self.assertRaises(StandardizeError):
                    driver._write_changes({path: b"new"}, lambda item: b"old")
            self.assertEqual(opened(path), b"old")
            self.assertFalse(any(".cxx-standardize-" in name
                                 for name in os.listdir(tmp)))

    def test_apply_repairs_merges_symlink_spellings(self):
        from cxx_tools.standardize.rename import driver
        with tempfile.TemporaryDirectory() as tmp:
            real = os.path.join(tmp, "real")
            os.makedirs(real)
            link = os.path.join(tmp, "link")
            os.symlink(real, link)
            path = os.path.join(real, "a.cpp")
            data = b"int m_a;\nint m_b;\n"
            with open(path, "wb") as stream:
                stream.write(data)
            repairs = [
                (os.path.join(link, "a.cpp"), 1, 5, "m_a", "t_a"),
                (path, 2, 5, "m_b", "t_b"),
            ]
            applied = driver._apply_repairs(
                repairs, {}, lambda item: data, bases=[tmp], content={})
            self.assertEqual(applied, 2)
            with open(path, "rb") as stream:
                self.assertEqual(stream.read(), b"int t_a;\nint t_b;\n")

    def test_write_changes_preserves_source_mode(self):
        from cxx_tools.standardize.rename import driver
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.cpp")
            with open(path, "wb") as stream:
                stream.write(b"old")
            os.chmod(path, 0o600)
            driver._write_changes({path: b"new"}, lambda item: b"old")
            self.assertEqual(opened(path), b"new")
            if os.name != "nt":
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


def opened(path):
    with open(path, "rb") as stream:
        return stream.read()


class TestPerformanceHelpers(unittest.TestCase):
    """行偏移缓存、重检并行与配置缓存的行为一致性。"""

    def test_line_starts_supports_precomputed_offsets(self):
        from cxx_tools.standardize.rename import verify
        data = b"alpha\n\tbeta alpha\n"
        starts = verify.line_starts(data)
        self.assertEqual(starts, [0, 6, 18])
        self.assertEqual(verify.repair_offset(data, 2, 2, "alpha", starts),
                         12)
        self.assertEqual(verify.line_offsets(data, 2, "alpha", starts), [12])

    def test_detect_parallel_matches_sequential(self):
        from cxx_tools.standardize.rename import scope as scope_module, verify
        from cxx_tools.common.pathmatch import ExcludeMatcher
        from cxx_tools.common.process import CommandResult
        with tempfile.TemporaryDirectory() as tmp:
            tus = []
            for index in range(3):
                tu = os.path.join(tmp, "a{0}.cpp".format(index))
                open(tu, "w").close()
                tus.append(tu)
            scope_obj = scope_module.Scope(
                tmp, tus, {os.path.realpath(tu) for tu in tus}, ".*", [],
                set(), ExcludeMatcher(tmp, []), [])

            def fake_run(command, *_args, **_kwargs):
                warning = ("{0}:1:5: warning: invalid case style for "
                           "parameter 'bad_name' "
                           "[readability-identifier-naming]").format(
                               command[-1])
                return CommandResult([], 0, warning, "", 0.0)

            with mock.patch.object(
                    verify, "run_command", side_effect=fake_run):
                sequential = verify.detect(scope_obj, "tidy", "db")
                parallel = verify.detect(scope_obj, "tidy", "db", workers=3)
            self.assertEqual(len(parallel), 3)
            self.assertEqual(parallel, sequential)
            self.assertTrue(all(item.endswith(":1:5") for item in parallel))


class TestDetectSkipNames(unittest.TestCase):
    """重检时按设计跳过下划线开头的符号。"""

    def test_underscore_warning_is_ignored_when_skipped(self):
        from cxx_tools.standardize.rename import scope as scope_module, verify
        from cxx_tools.common.pathmatch import ExcludeMatcher
        from cxx_tools.common.process import CommandResult
        with tempfile.TemporaryDirectory() as tmp:
            tu = os.path.join(tmp, "a.cpp")
            open(tu, "w").close()
            scope_obj = scope_module.Scope(
                tmp, [tu], {os.path.realpath(tu)}, ".*", [], set(),
                ExcludeMatcher(tmp, []), [])
            warning = (tu + ":1:5: warning: invalid case style for "
                       "parameter '_title' [readability-identifier-naming]")
            result = CommandResult([], 0, warning, "", 0.0)
            with mock.patch.object(
                    verify, "run_command", return_value=result):
                self.assertEqual(
                    verify.detect(scope_obj, "tidy", "db", {"_title"}),
                    [])
                self.assertEqual(
                    len(verify.detect(scope_obj, "tidy", "db")), 1)


class TestConsequenceRepairs(RenameTestCase):
    """改名后仍能解析到同名声明时的"后果型"报错修复。"""

    def _cfg(self):
        return {"root": str(self.root), "build_dir": "build"}

    def test_arrow_error_uses_identifier_before_arrow(self):
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int f() {\n\tPrint->go();\n}\n")
        output = ("src/a.cpp:2:14: error: base operand of '->' is not a "
                  "pointer\n"
                  "  2 | \tPrint->go();\n"
                  "    | \t     ^~\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(repairs, [("src/a.cpp", 2, 14, "Print", "t_Print")])

    def test_qualified_arrow_is_not_guessed(self):
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int f() {\n\tobj.Print->go();\n}\n")
        output = ("src/a.cpp:2:16: error: base operand of '->' is not a "
                  "pointer\n"
                  "  2 | \tobj.Print->go();\n"
                  "    | \t        ^~\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(repairs, [])

    def test_parenthesized_base_arrow_is_skipped(self):
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int f() {\n\tfoo(Print)->go();\n}\n")
        output = ("src/a.cpp:2:13: error: base operand of '->' is not a "
                  "pointer\n"
                  "  2 | \tfoo(Print)->go();\n"
                  "    | \t           ^~\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(repairs, [])

    def test_initializer_error_past_eof_is_ignored(self):
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int a;\nint b;\n")
        output = (
            "src/a.cpp:100:5: error: no match for 'operator=' (operand types "
            "are 'std::vector<X>' and '<brace-enclosed initializer list>')\n"
            "  100 |     };\n"
            "      |     ^\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(repairs, [])

    def test_lvalue_error_uses_identifier_at_column(self):
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int f() {\n    Print = x;\n}\n")
        output = ("src/a.cpp:2:5: error: lvalue required as left operand of "
                  "assignment\n"
                  "  2 |     Print = x;\n"
                  "    |     ^~~~~\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(repairs, [("src/a.cpp", 2, 5, "Print", "t_Print")])

    def test_initializer_block_skips_qualified_member(self):
        from cxx_tools.standardize.rename import driver
        self._write(
            "src/a.cpp",
            "void f() {\n"
            "    items = {\n"
            "        {1, Enum::Print},\n"
            "    };\n"
            "}\n")
        output = (
            "src/a.cpp:4:5: error: no match for 'operator=' (operand types "
            "are 'std::vector<X>' and '<brace-enclosed initializer list>')\n"
            "  4 |     };\n"
            "    |     ^\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(repairs, [])

    def test_initializer_error_repairs_old_names_inside_block(self):
        from cxx_tools.standardize.rename import driver
        self._write(
            "src/a.cpp",
            "void f() {\n"
            "    items = {\n"
            "        {1, Print},\n"
            "        {2, Keep},\n"
            "    };\n"
            "}\n")
        output = (
            "src/a.cpp:5:5: error: no match for 'operator=' (operand types "
            "are 'std::vector<X>' and '<brace-enclosed initializer list>')\n"
            "  5 |     };\n"
            "    |     ^\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(repairs, [("src/a.cpp", 3, 13, "Print", "t_Print")])


class TestDisplayColumns(unittest.TestCase):
    """GCC 显示列（Tab 展开、CJK 双宽）与字节偏移的换算。"""

    def test_tab_expands_to_next_tab_stop(self):
        from cxx_tools.standardize.rename import verify
        line = "\tkey(key),".encode("utf-8")
        self.assertEqual(verify.display_column(line, 1), 9)
        self.assertEqual(verify.display_column(line, 5), 13)

    def test_wide_characters_count_as_two_columns(self):
        from cxx_tools.standardize.rename import verify
        line = '  const char* s = "中文"; return key;'.encode("utf-8")
        self.assertEqual(
            verify.display_column(line, line.find(b"key")), 34)

    def test_repair_offset_uses_display_column_for_tab_indent(self):
        from cxx_tools.standardize.rename import verify
        data = "int f() {\n\tkey(key),\n}\n".encode("utf-8")
        # GCC 的 3:9 指向 Tab 缩进后第一个 key（成员初始化器的名字）。
        self.assertEqual(verify.repair_offset(data, 2, 9, "key"), 11)
        # 13 是同一行第二个 key（参数）。
        self.assertEqual(verify.repair_offset(data, 2, 13, "key"), 15)


class TestCompileRepairs(RenameTestCase):
    """编译器建议的定点修复。"""

    def test_compiler_relative_path_is_resolved(self):
        from cxx_tools.standardize.rename import driver
        self._write("data/Pack.cpp", "int m_amount;\n")
        bases = [str(self.root), str(self.root / "build")]
        resolved = driver._resolve_repair_file("../data/Pack.cpp", bases)
        self.assertEqual(resolved, str(self.root / "data" / "Pack.cpp"))
        self.assertIsNone(
            driver._resolve_repair_file("../missing/Pack.cpp", bases))

    def test_missing_member_prefers_member_final(self):
        output = ("a.cpp:1:5: error: class 'Q' does not have any field "
                  "named 'key'\n")
        repairs = verify.parse_repairs(
            output, {}, None, {"key": "t_key"}, {"key": {"t_key", "a_key"}})
        self.assertEqual(repairs[0][3:], ("key", "t_key"))

    def test_ambiguous_name_uses_suggestion(self):
        output = ("a.cpp:1:5: error: 'key' was not declared in this scope; "
                  "did you mean 'a_key'?\n")
        repairs = verify.parse_repairs(
            output, {}, {"key": "a_key"}, {"key": "a_key"},
            {"key": {"a_key", "t_key"}})
        self.assertEqual(repairs[0][3:], ("key", "a_key"))

    def test_member_repair_messages_are_accepted(self):
        output = (
            "a.cpp:1:5: error: class 'Q' does not have any field named "
            "'_keyCode'\n"
            "a.cpp:2:5: error: '_registered' was not declared in this scope; "
            "did you mean 't_registered'?\n")
        repairs = verify.parse_repairs(
            output, {"_keyCode": "t_key_code", "_registered": "t_registered"},
            member_renames={"_keyCode": "t_key_code",
                            "_registered": "t_registered"})
        self.assertEqual([item[3] for item in repairs],
                         ["_keyCode", "_registered"])

    def test_ambiguous_line_is_skipped_instead_of_guessed(self):
        from cxx_tools.standardize.rename import driver
        source = self._write(
            "data/Pack.cpp",
            "x = m_amount + m_amount;\n")
        scope_obj = self._scope(["data/Pack.cpp"])
        reader = self._reader(
            {"data/Pack.cpp": "x = m_amount + m_amount;\n"})
        originals = {}
        skipped = []
        applied = driver._apply_repairs(
            [("data/Pack.cpp", 1, 20, "m_amount", "t_amount")],
            originals, reader, scope_obj, [str(self.root)], skipped=skipped)
        self.assertEqual(applied, 0)
        self.assertEqual(skipped, [(str(source), "m_amount", "offset")])
        self.assertEqual(open(source, encoding="utf-8").read(),
                         "x = m_amount + m_amount;\n")

    def test_unique_final_wins_over_compiler_suggestion(self):
        output = ("a.cpp:1:5: error: 'out_addr' was not declared in this "
                  "scope; did you mean 't_addr'?\n")
        repairs = verify.parse_repairs(
            output, {"out_addr": "t_out_addr"}, None, None,
            {"out_addr": {"t_out_addr"}})
        self.assertEqual(repairs[0][3:], ("out_addr", "t_out_addr"))

    def test_member_error_uses_member_final_even_if_suggestion_differs(self):
        output = ("a.cpp:1:5: error: 'const struct ZtAppItem' has no member "
                  "named 'out_addr'; did you mean 't_addr'?\n")
        repairs = verify.parse_repairs(
            output, {}, None, {"out_addr": "t_out_addr"},
            {"out_addr": {"t_out_addr", "a_out_addr"}})
        self.assertEqual(repairs[0][3:], ("out_addr", "t_out_addr"))

    def test_ambiguous_suggestion_outside_finals_is_rejected(self):
        output = ("a.cpp:1:5: error: 'key' was not declared in this scope; "
                  "did you mean 'other'?\n")
        rejected = []
        repairs = verify.parse_repairs(
            output, {}, {"key": "a_key"}, {"key": "t_key"},
            {"key": {"a_key", "t_key"}}, rejected)
        self.assertEqual(repairs, [])
        self.assertEqual(rejected[0][2:], ("key", "ambiguous final: a_key, t_key"))

    def test_repairs_outside_scope_are_skipped(self):
        from cxx_tools.standardize.rename import driver
        inside = self._write("data/Pack.cpp", "int m_amount;\n")
        outside = self._write("other/Pack.cpp", "int m_amount;\n")
        scope_obj = self._scope(["data/Pack.cpp"])
        reader = self._reader({"data/Pack.cpp": "int m_amount;\n"})
        originals = {}
        applied = driver._apply_repairs(
            [(outside, 1, 5, "m_amount", "t_amount"),
             (inside, 1, 5, "m_amount", "t_amount")],
            originals, reader, scope_obj, [str(self.root)])
        self.assertEqual(applied, 1)
        self.assertEqual(open(inside, encoding="utf-8").read(),
                         "int t_amount;\n")
        self.assertEqual(open(outside, encoding="utf-8").read(),
                         "int m_amount;\n")


class TestDatabaseAbsolutize(RenameTestCase):
    """编译数据库的 -I 相对路径要绝对化，header-filter 才能匹配。"""

    def _database(self, arguments):
        build = self.root / "build"
        build.mkdir(exist_ok=True)
        (self.root / "src").mkdir(exist_ok=True)
        (self.root / "src" / "a.cpp").write_text("int x;\n", encoding="utf-8")
        (build / "compile_commands.json").write_text(
            json.dumps([{
                "directory": str(build),
                "file": "../src/a.cpp",
                "arguments": arguments,
            }]), encoding="utf-8")
        return str(build)

    def test_relative_include_dirs_are_absolutized(self):
        build = self._database(
            ["g++", "-I.", "-I../include", "-isystem", "../sys",
             "-iquote=../q", "-c", "../src/a.cpp"])
        target = database.absolutize(build)
        entries = json.loads(
            open(os.path.join(target, "compile_commands.json"),
                 encoding="utf-8").read())
        arguments = entries[0]["arguments"]
        self.assertIn("-I" + str(self.root / "build"), arguments)
        self.assertIn("-I" + str(self.root / "include"), arguments)
        self.assertIn("-isystem", arguments)
        self.assertIn(str(self.root / "sys"), arguments)
        self.assertIn("-iquote=" + str(self.root / "q"), arguments)
        self.assertNotIn("command", entries[0])

    def test_absolute_database_is_untouched(self):
        include = (r"C:\Windows\System32" if os.name == "nt"
                   else "/usr/include")
        build = self._database(
            ["g++", "-I" + include, "-c", "../src/a.cpp"])
        self.assertEqual(database.absolutize(build), build)


class TestRelativeDatabase(RenameTestCase):
    """编译数据库里的相对路径要相对条目目录解析。"""

    def test_relative_file_is_resolved_against_directory(self):
        source = self._write("src/a.cpp", "int m_x;\n")
        database = self.root / "build"
        database.mkdir()
        (database / "compile_commands.json").write_text(
            json.dumps([{
                "directory": str(database),
                "file": "../src/a.cpp",
                "arguments": ["g++", "-c", "../src/a.cpp"],
            }]), encoding="utf-8")
        cfg = {
            "root": str(self.root),
            "paths": [str(self.root / "src")],
            "exclude": [],
            "build_dir": str(database),
            "stage_dir": str(self.root / ".standardize"),
        }
        built = scope.build_scope(cfg, [source], str(database))
        self.assertEqual(built.tus, [source])


class TestHeaderFilter(RenameTestCase):
    """header-filter 正则必须兼容 LLVM 的 POSIX ERE 子集。"""

    def test_directory_and_file_paths(self):
        directory = self.root / "src"
        directory.mkdir()
        file_path = self._write("main.cpp", "")
        pattern = scope._header_filter([str(directory), file_path])
        self.assertTrue(pattern.startswith("^("))
        self.assertNotIn("(?:", pattern)
        self.assertIn(r"main\.cpp$", pattern)

    def test_excluded_directories_are_not_in_scope(self):
        matcher = ExcludeMatcher(str(self.root), ["third_party"],
                                 component_names=True)
        scope_obj = scope.Scope(
            str(self.root), [], set(), "", [], set(), matcher, [])
        self.assertTrue(scope_obj.excluded(str(self.root / "third_party" / "a.h")))
        self.assertFalse(scope_obj.excluded(str(self.root / "src" / "a.cpp")))


class TestVerifyHelpers(RenameTestCase):
    """判卷辅助：命名告警行解析。"""

    def test_naming_warning_regex(self):
        line = ("/p/src/a.cpp:12:5: warning: invalid case style for member "
                "'m_x' [readability-identifier-naming]")
        match = verify._NAMING_WARNING.match(line)
        self.assertIsNotNone(match)
        self.assertEqual(match.group("file"), "/p/src/a.cpp")
        self.assertEqual(match.group("line"), "12")



if __name__ == "__main__":
    unittest.main()
