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
from cxx_tools.standardize import config, yaml_scalar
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

    def test_identical_prefixes_enable_kind_without_prefix_change(self):
        # 旧前缀 == 新前缀表示"仅启用该 kind、不迁移前缀"（纯大小写/后缀
        # 规则用；apply 会为该 kind 追加轮次）。含两者都为空的情况。
        cfg = self._load(
            '[standardize]\nrename_swaps = [["Member", "m_", "m_"]]\n')
        self.assertEqual(cfg["rename_swaps"], [("Member", "m_", "m_")])
        cfg = self._load(
            '[standardize]\nrename_swaps = [["Function", "", ""]]\n')
        self.assertEqual(cfg["rename_swaps"], [("Function", "", "")])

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

    def test_dump_config_honours_explicit_config_file(self):
        """显式 ``clang_tidy_config`` 必须传给 ``--dump-config``。

        否则项目把 ``.clang-tidy`` 放在集中目录（配置里已用
        ``clang_tidy_config`` 指定）时，改名模式读不到命名规则，直接报
        "add naming rules to .clang-tidy first"——与普通流水线的口径不一致。
        """
        from cxx_tools.common.process import CommandResult
        with mock.patch.object(
                derived, "run_command",
                return_value=CommandResult([], 0, self._DUMP, "", 0.0)
        ) as runner:
            derived.dump_config("tidy", "db", "tu.cpp",
                                config_file="/proj/tools/.clang-tidy")
        command = runner.call_args.args[0]
        self.assertIn("--config-file=/proj/tools/.clang-tidy", command)

    def test_dump_config_without_explicit_file_omits_config_file(self):
        from cxx_tools.common.process import CommandResult
        with mock.patch.object(
                derived, "run_command",
                return_value=CommandResult([], 0, self._DUMP, "", 0.0)
        ) as runner:
            derived.dump_config("tidy", "db", "tu.cpp")
        command = runner.call_args.args[0]
        self.assertFalse(any(
            item.startswith("--config-file=") for item in command))


class TestDeriveConfigsExplicitConfig(RenameTestCase):
    """改名流水线把 ``clang_tidy_config`` 一路带到 ``--dump-config``。"""

    def test_derive_configs_forwards_explicit_config(self):
        from unittest import mock
        from cxx_tools.common.pathmatch import ExcludeMatcher
        from cxx_tools.standardize.rename import driver, scope as scope_module
        tu = self._write("src/a.cpp", "int main() { return 0; }\n")
        scope_obj = scope_module.Scope(
            str(self.root), [tu], {os.path.realpath(tu)}, ".*", [], set(),
            ExcludeMatcher(str(self.root), [], component_names=True), [])
        work = str(self.root / "work")
        os.makedirs(work)
        with mock.patch.object(driver.derived, "dump_config") as dump:
            dump.return_value = (
                "Checks: '-*'\nCheckOptions:\n"
                "  readability-identifier-naming.VariableCase: CamelCase\n")
            with mock.patch.object(driver.derived, "write_config",
                                   return_value=os.path.join(work, "c.yaml")):
                driver._derive_configs(
                    scope_obj, "tidy", "db", work, [], 1, {},
                    config_file="/proj/tools/.clang-tidy")
        self.assertEqual(
            dump.call_args.kwargs.get("config_file"),
            "/proj/tools/.clang-tidy")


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


class TestParseFixesDoubleQuoted(RenameTestCase):
    """llvm::yaml 的双引号标量（非 ASCII 路径的真实形状）。

    ``llvm::yaml`` 只在必须加引号时加引号：路径含非 ASCII 字符（中文目录）
    时输出双引号标量，而 Message 仍是单引号。只脱单引号的旧实现会把引号留在
    路径里，之后按相对路径拼到编译数据库目录上，改名整条流程以
    "cannot read .../\"/abs/中文/a.cpp\"" 致命失败。
    """

    _YAML = (
        "---\n"
        "MainSourceFile:  \"/\u684c\u9762/p/src/a.cpp\"\n"
        "Diagnostics:\n"
        "  - DiagnosticName:  readability-identifier-naming\n"
        "    DiagnosticMessage:\n"
        "      Message:         'invalid case style for struct ''Doorbell'''\n"
        "      FilePath:        \"/\u684c\u9762/p/src/a.h\"\n"
        "      FileOffset:      4151\n"
        "      Replacements:\n"
        "        - FilePath:        \"/\u684c\u9762/p/src/a.cpp\"\n"
        "          Offset:          1868\n"
        "          Length:          8\n"
        "          ReplacementText: doorbell\n")

    def test_double_quoted_paths_are_decoded(self):
        path = self._write("dq.yaml", self._YAML)
        fixes = export.parse_fixes(path, "/\u684c\u9762/p/src/a.cpp")
        self.assertEqual(len(fixes), 1)
        # 引号必须脱掉，否则这个拼写既不绝对也不存在。
        self.assertEqual(fixes[0].path, "/\u684c\u9762/p/src/a.cpp")
        self.assertEqual(fixes[0].kind, "struct")
        self.assertEqual(fixes[0].offset, 1868)
        self.assertEqual(fixes[0].text, "doorbell")

    def test_mixed_quote_styles_share_one_decoder(self):
        # 同一份 YAML 里 Message 是单引号、FilePath 是双引号：两种风格都要对。
        path = self._write("mixed.yaml", self._YAML)
        fixes = export.parse_fixes(path, "tu")
        self.assertEqual(fixes[0].kind, "struct")
        self.assertFalse(any('"' in fix.path for fix in fixes))


class TestYamlScalar(unittest.TestCase):
    """共用标量解码器的三种标量形状。"""

    def test_bare_value_untouched(self):
        self.assertEqual(yaml_scalar.decode_scalar("main.cpp"), "main.cpp")

    def test_single_quote_undoubling(self):
        self.assertEqual(
            yaml_scalar.decode_scalar("'it''s.cpp'"), "it's.cpp")

    def test_double_quote_unescaping(self):
        # YAML 双引号里 \\ 表示一个反斜杠，\" 表示一个双引号。
        self.assertEqual(yaml_scalar.decode_scalar(r'"a\\b"'), "a\\b")
        self.assertEqual(yaml_scalar.decode_scalar(r'"say \"hi\""'),
                         'say "hi"')

    def test_single_char_is_not_a_quoted_scalar(self):
        self.assertEqual(yaml_scalar.decode_scalar("'"), "'")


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


    def test_ambiguous_name_is_not_readded_after_third_kind(self):
        """同名三种 kind 时名称级映射必须保持"不可判定"，不能回填单值。

        成员、参数、局部变量都叫 ``key`` 时终名各不相同：预处理残留扫描
        不能用其中任意一个终名替换全部同名 token，否则会把宏体里的用法改错。
        """
        text = "int key;\nint key;\nint key;\n"
        source = self._write("include/a.h", text)
        scope_obj = self._scope(["include/a.h"])
        reader = self._reader({"include/a.h": text})
        data = text.encode("utf-8")
        offsets = [index for index in range(len(text))
                   if text.startswith("key", index)]
        fixes = [
            self._fix(source, offsets[0], 3, "__cxx_rn_Member_key",
                      kind="member", group=0),
            self._fix(source, offsets[1], 3, "__cxx_rn_Parameter_key",
                      kind="parameter", group=1),
            self._fix(source, offsets[2], 3, "__cxx_rn_LocalVariable_key",
                      kind="local variable", group=2),
        ]
        plan = edits.build_plan(
            fixes, scope_obj, reader,
            [("Member", "m_", "t_"), ("Parameter", "a_", "a_"),
             ("LocalVariable", "v_", "l_")])
        self.assertEqual(plan.finals["key"], {"t_key", "a_key", "l_key"})
        self.assertNotIn("key", plan.renames)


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

    def test_object_like_macro_with_parenthesized_body_is_renamed(self):
        # S13：`#define X (name)` 是对象式宏（宏名与 `(` 之间有空白），
        # 宏体整体是括号表达式；不能按函数式宏把 `name` 当宏参数跳过。
        source = ("#define VALUE (v_count)\n"
                  "#define PAIR (v_a, v_b)\n"
                  "int x = VALUE;\n")
        rendered = edits.render(
            source.encode("utf-8"), [],
            {"v_count": "t_count", "v_a": "t_a", "v_b": "t_b"})
        result = rendered.decode("utf-8")
        self.assertIn("#define VALUE (t_count)", result)
        self.assertIn("#define PAIR (t_a, t_b)", result)

    def test_function_like_macro_still_skips_parameters(self):
        # S13 的另一半：宏名与 `(` 之间无空白才是函数式宏，参数不改。
        source = "#define VALUE(v_count) (v_count)\n"
        rendered = edits.render(
            source.encode("utf-8"), [],
            {"v_count": "t_count"})
        self.assertEqual(rendered.decode("utf-8"), source)

    def test_raw_string_literal_contents_are_not_rewritten(self):
        # S2：C++ 原始字符串里可以含未转义的引号，简易状态机会在内容里的
        # 第一个 `"` 处提前结束，把后面的宏名当代码改掉。
        source = ('#define M_LIMIT 10\n'
                  'static const char *kJson = '
                  'R"({"macro": "M_LIMIT"})";\n'
                  'int limit = M_LIMIT;\n')
        rendered = edits.render(
            source.encode("utf-8"), [], {},
            macro_renames={"M_LIMIT": "LIMIT"})
        result = rendered.decode("utf-8")
        self.assertIn('R"({"macro": "M_LIMIT"})"', result)
        self.assertIn("int limit = LIMIT;", result)

    def test_raw_string_prefixes_are_not_rewritten(self):
        # S2：u8R/LR/uR/UR 前缀的原始字符串与 R 一样要整段跳过。
        for prefix in ("R", "u8R", "LR", "uR", "UR"):
            source = ('#define M_LIMIT 10\n'
                      'static const char *s = {0}"tag(M_LIMIT)tag";\n'
                      'int limit = M_LIMIT;\n').format(prefix)
            rendered = edits.render(
                source.encode("utf-8"), [], {},
                macro_renames={"M_LIMIT": "LIMIT"})
            result = rendered.decode("utf-8")
            self.assertIn('{0}"tag(M_LIMIT)tag"'.format(prefix), result)
            self.assertIn("int limit = LIMIT;", result)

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

    def test_pass_kinds_include_all_exported_kinds(self):
        # S5：apply 的轮次必须覆盖导出结果里出现的全部 kind，否则 dry-run
        # 展示、判卷也会统计的其它规则修复在 apply 时被丢弃，重检必回滚。
        from cxx_tools.standardize.rename import driver, export
        fixes = [
            export.RawFix("member", "a.cpp", 0, 3, "x", "a.cpp"),
            export.RawFix("function", "a.cpp", 4, 3, "y", "a.cpp"),
            export.RawFix("member", "a.cpp", 8, 3, "z", "a.cpp"),
        ]
        self.assertEqual(driver._pass_kinds(["Member"], fixes),
                         ["Member", "function"])

    def test_pass_kinds_keep_declared_order_and_drop_duplicates(self):
        from cxx_tools.standardize.rename import driver, export
        fixes = [export.RawFix("member", "a.cpp", 0, 3, "x", "a.cpp")]
        self.assertEqual(
            driver._pass_kinds(["Parameter", "Member", "Parameter"], fixes),
            ["Parameter", "Member"])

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

    def test_write_changes_records_only_files_written(self):
        """H3：外部已修改的文件在写入前就失败，不能算"写过"。"""
        from cxx_tools.standardize.rename import driver
        with tempfile.TemporaryDirectory() as tmp:
            first = os.path.join(tmp, "a.cpp")
            second = os.path.join(tmp, "b.cpp")
            with open(first, "wb") as stream:
                stream.write(b"old")
            with open(second, "wb") as stream:
                stream.write(b"user edit")
            written = set()
            with self.assertRaises(StandardizeError):
                driver._write_changes(
                    {first: b"new-a", second: b"new-b"},
                    lambda item: b"old", written)
            self.assertEqual(written, {first})
            self.assertEqual(normalized_bytes(opened(first)), b"new-a")
            self.assertEqual(normalized_bytes(opened(second)), b"user edit")


class TestMacroOnlyRender(RenameTestCase):
    """M5：只剩宏改名（renames 为空）时仍要扫描全部作用域文件。"""

    def test_macro_only_plan_renders_scope_files(self):
        from cxx_tools.standardize.rename import driver, edits
        first = self._write("src/a.cpp", "#define OLD 1\nint x = OLD;\n")
        second = self._write("src/b.h", "#ifdef OLD\nint y = OLD;\n#endif\n")
        scope_obj = self._scope(["src/a.cpp", "src/b.h"])
        plan = edits.Plan()
        plan.macro_renames = {"OLD": "NEW"}
        read = self._reader({
            "src/a.cpp": "#define OLD 1\nint x = OLD;\n",
            "src/b.h": "#ifdef OLD\nint y = OLD;\n#endif\n"})
        changes = driver._render_changes(plan, scope_obj, read)
        self.assertEqual(
            set(changes),
            {os.path.realpath(first), os.path.realpath(second)})
        for text in changes.values():
            self.assertIn(b"NEW", text)
            self.assertNotIn(b"OLD", text)


class TestRollbackOnlyWritten(RenameTestCase):
    """H3：失败回滚只恢复本次实际写过的文件。"""

    def _cfg(self):
        return {"root": str(self.root),
                "stage_dir": str(self.root / ".standardize"),
                "diff": str(self.root / "standardize.diff"),
                "rename_compile": []}

    def _write_bytes(self, name, data):
        """按原始字节写夹具文件（Windows 文本模式会把 ``\\n`` 翻译成 CRLF）。"""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    def test_apply_run_keeps_external_edit_on_failure(self):
        from contextlib import redirect_stdout
        import io as io_module
        from cxx_tools.standardize.rename import driver
        # 夹具必须按原始 LF 字节写盘：Windows 的写文本模式会输出 CRLF，
        # 与 _write_changes 用的原始内容断言不一致（会误判成"外部已修改"）。
        written_path = self._write_bytes("src/written.cpp",
                                         b"int old_written;\n")
        external = self._write_bytes("src/external.cpp", b"int user_edit;\n")
        cfg = self._cfg()

        def fake_apply(cfg_arg, scope_arg, tidy, database, work, swaps,
                       kinds, originals, skipped_names, workers, dump_cache,
                       written):
            originals[written_path] = b"int old_written;\n"
            # 外部文件被记进 originals（像旧实现那样准备回滚），但本次没有
            # 写它：回滚必须保持用户的并发编辑。
            originals[external] = b"int old_external;\n"
            driver._write_changes({written_path: b"int new_written;\n"},
                                  lambda item: b"int old_written;\n", written)
            raise StandardizeError("boom")

        buffer = io_module.StringIO()
        with mock.patch.object(driver, "_print_scope"), \
                mock.patch.object(driver, "_discover_fixes",
                                  return_value=[]), \
                mock.patch.object(driver, "_warn_silent_export"), \
                mock.patch.object(driver, "_apply_passes",
                                  side_effect=fake_apply), \
                redirect_stdout(buffer):
            with self.assertRaises(StandardizeError):
                driver._apply_run(cfg, None, "tidy", "db", str(self.root),
                                  [], [], 1, {})
        self.assertEqual(normalized_bytes(opened(written_path)),
                         b"int old_written;\n")
        self.assertEqual(normalized_bytes(opened(external)),
                         b"int user_edit;\n")
        self.assertIn("rolled back 1 file(s)", buffer.getvalue())


def opened(path):
    with open(path, "rb") as stream:
        return stream.read()


def normalized_bytes(data):
    """把 CRLF 归一成 LF，供"原始字节"断言跨平台使用。

    产品写回走二进制路径、保留原始字节；测试夹具如果按文本模式写盘，
    Windows 会按 ``os.linesep`` 输出 CRLF，直接比较 ``b"...\\n"`` 会误报。
    """
    return data.replace(b"\r\n", b"\n")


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
                Path(tu).write_bytes(b"")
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
            Path(tu).write_bytes(b"")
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

    def test_single_line_initializer_on_error_line_is_repaired(self):
        """M3：``= {`` 与错误行同一行时也要修错误行本身（旧实现漏掉）。"""
        from cxx_tools.standardize.rename import driver, verify
        line = "    items = {1, Print};"
        self._write(
            "src/a.cpp",
            "int Print = 0;\n"
            "void f() {\n" + line + "\n}\n")
        raw = line.encode("utf-8")
        column = verify.display_column(raw, raw.index(b"Print"))
        output = (
            "src/a.cpp:3:5: error: no match for 'operator=' (operand types "
            "are 'std::vector<X>' and '<brace-enclosed initializer list>')\n"
            "  3 | {0}\n"
            "    |     ^\n").format(line)
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(
            repairs, [("src/a.cpp", 3, column, "Print", "t_Print")])

    def test_initializer_without_block_header_only_scans_error_line(self):
        """M3：找不到 ``= {`` 时不得回扫 60 行改写无关的同名 token。"""
        from cxx_tools.standardize.rename import driver, verify
        line = "    return {Print};"
        lines = ["int Print = 0;", "void f() {"] + ["    int pad%d = 0;" % i
                                                    for i in range(6)]
        lines.extend([line, "}"])
        self._write("src/a.cpp", "\n".join(lines) + "\n")
        line_no = lines.index(line) + 1
        raw = line.encode("utf-8")
        column = verify.display_column(raw, raw.index(b"Print"))
        output = (
            "src/a.cpp:{0}:5: error: no match for 'operator=' (operand types "
            "are 'X' and '<brace-enclosed initializer list>')\n"
            "  {0} | {1}\n").format(line_no, line)
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        # 只修错误行；第 1 行的同名全局变量/局部变量保持不动。
        self.assertEqual(
            repairs, [("src/a.cpp", line_no, column, "Print", "t_Print")])

    def test_lvalue_error_after_non_ascii_literal_keeps_column(self):
        """非 ASCII 字面量在报错 token 之前时列号按原文换算。

        ``strip_cpp_literals`` 把每个中文字符压成一个空格：用**掩码**前缀的
        字节长度当偏移会少算字节，换算出的显示列与编译器报的列号对不上，
        定点修复被静默放弃（编译门禁可能因此整体失败）。
        """
        from cxx_tools.standardize.rename import driver, verify
        line = '    foo(u8"一二三四五", Print) = x;'
        self._write("src/a.cpp", "int f() {\n" + line + "\n}\n")
        raw = line.encode("utf-8")
        column = verify.display_column(raw, raw.index(b"Print"))
        output = (
            "src/a.cpp:2:{0}: error: lvalue required as left operand of "
            "assignment\n"
            "  2 | {1}\n").format(column, line)
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(
            repairs, [("src/a.cpp", 2, column, "Print", "t_Print")])

    def test_arrow_error_after_non_ascii_literal_keeps_column(self):
        """``->`` 报错位置前的 token 定位同样不能用掩码字节偏移。"""
        from cxx_tools.standardize.rename import driver, verify
        line = '\tfoo(u8"中文", Print->go());'
        self._write("src/a.cpp", "int f() {\n" + line + "\n}\n")
        raw = line.encode("utf-8")
        column = verify.display_column(raw, raw.index(b"->"))
        output = (
            "src/a.cpp:2:{0}: error: base operand of '->' is not a "
            "pointer\n"
            "  2 | {1}\n").format(column, line)
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(
            repairs, [("src/a.cpp", 2, column, "Print", "t_Print")])

    def test_initializer_column_after_non_ascii_literal_is_correct(self):
        """初始化列表块里补的列号也要按原文计算。"""
        from cxx_tools.standardize.rename import driver, verify
        line = '        {1, u8"中文", Print},'
        self._write(
            "src/a.cpp",
            "void f() {\n"
            "    items = {\n"
            + line + "\n"
            "        {2, Keep},\n"
            "    };\n"
            "}\n")
        raw = line.encode("utf-8")
        column = verify.display_column(raw, raw.index(b"Print"))
        output = (
            "src/a.cpp:5:5: error: no match for 'operator=' (operand types "
            "are 'std::vector<X>' and '<brace-enclosed initializer list>')\n"
            "  5 |     };\n"
            "    |     ^\n")
        repairs = driver._consequence_repairs(
            output, self._cfg(), {"Print": "t_Print"}, None)
        self.assertEqual(
            repairs, [("src/a.cpp", 3, column, "Print", "t_Print")])


class TestKeepGoing(unittest.TestCase):
    """修补轮按构建工具追加 keep-going 开关（Windows 的工具名也要认得出）。

    make 系（含 mingw32-make 与 .exe/.cmd/.bat 路径）用 GNU make 的 ``-k``；
    nmake 用 ``/K``；jom 是 nmake 兼容克隆，同样用 ``/K``。
    """

    def test_make_family_names_get_gdash_k(self):
        from cxx_tools.standardize.rename import driver
        for command in (["make", "-j4"], ["gmake"], ["mingw32-make", "-j4"],
                        ["/usr/bin/make.exe"], ["make.cmd"]):
            with self.subTest(command=command):
                self.assertEqual(driver._keep_going(command),
                                 command + ["-k"])

    def test_nmake_and_jom_get_slash_k(self):
        from cxx_tools.standardize.rename import driver
        for command in (["nmake"], ["nmake.exe"], ["C:/VS/nmake.cmd"],
                        ["jom", "-j4"], ["jom.exe"]):
            with self.subTest(command=command):
                self.assertEqual(driver._keep_going(command),
                                 command + ["/K"])

    def test_existing_keep_going_flag_is_not_duplicated(self):
        from cxx_tools.standardize.rename import driver
        for command in (["make", "-k"], ["nmake", "/K"], ["jom", "/k"]):
            with self.subTest(command=command):
                self.assertEqual(driver._keep_going(command), command)

    def test_non_build_tool_commands_are_untouched(self):
        from cxx_tools.standardize.rename import driver
        for command in (["cmake", "--build", "build"], ["ninja"],
                        ["ninja-build"], []):
            with self.subTest(command=command):
                self.assertEqual(driver._keep_going(command), command)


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

    def test_repair_offset_does_not_trust_byte_shortcut_with_cjk(self):
        # S6：CJK 双宽字符让显示列小于字节偏移，column-1 可能恰好等于
        # 另一个同名 token 的字节偏移；必须按显示列精确比对。
        from cxx_tools.standardize.rename import verify
        data = '    foo(u8"一二三四五", key, key);\n'.encode("utf-8")
        # 第二个 key 的显示列是 30，字节偏移是 34；第一个 key 的字节偏移
        # 恰好是 29（= column-1），旧实现会选中它。
        self.assertEqual(verify.repair_offset(data, 1, 30, "key"), 34)
        # 显示列对不上任何候选时返回 None，交给"唯一出现才修"的兜底。
        self.assertIsNone(verify.repair_offset(data, 1, 19, "key"))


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

    def test_clang_no_member_in_message_uses_member_name(self):
        # S7：Clang 措辞 ``no member named 'x' in 'T'`` 的类型名在旧名之后，
        # 取最后一个引号名会把 T 当成旧名、把可修复项判成不可修复。
        output = ("a.cpp:1:5: error: no member named 'is_active' in 'Goo'; "
                  "did you mean 't_is_active'?\n")
        repairs = verify.parse_repairs(
            output, {"is_active": "t_is_active"}, None,
            {"is_active": "t_is_active"}, {"is_active": {"t_is_active"}})
        self.assertEqual(repairs[0][3:], ("is_active", "t_is_active"))

    def test_clang_no_member_in_message_skips_type_name(self):
        # 旧名不在计划里时应按旧名拒绝，而不是把类型名当旧名拒绝。
        output = ("a.cpp:1:5: error: no member named 'is_active' in 'Goo'; "
                  "did you mean 't_is_active'?\n")
        rejected = []
        repairs = verify.parse_repairs(
            output, {}, None, None, None, rejected)
        self.assertEqual(repairs, [])
        self.assertEqual(rejected[0][2], "is_active")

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
        self.assertEqual(Path(source).read_text(encoding="utf-8"),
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
        self.assertEqual(Path(inside).read_text(encoding="utf-8"),
                         "int t_amount;\n")
        self.assertEqual(Path(outside).read_text(encoding="utf-8"),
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
            Path(os.path.join(target, "compile_commands.json")).read_text(
                encoding="utf-8"))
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

    def test_separate_include_flag_is_absolutized(self):
        """M4：``-I <dir>`` 分开写法也要按条目目录绝对化。"""
        build = self._database(
            ["g++", "-I", "../include", "-c", "../src/a.cpp"])
        target = database.absolutize(build)
        self.assertNotEqual(target, build)
        entries = json.loads(
            Path(os.path.join(target, "compile_commands.json")).read_text(
                encoding="utf-8"))
        arguments = entries[0]["arguments"]
        self.assertIn("-I", arguments)
        self.assertIn(str(self.root / "include"), arguments)
        self.assertNotIn("../include", arguments)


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


class TestTestProjectBuildDir(RenameTestCase):
    """测试工程构建目录不能被当改名候选/未覆盖源码（S17 同源）。

    ``[test_project].build_dir`` 默认是 ``<主 build_dir>-tests``，不在主
    build_dir 之下；``paths = ["."]`` 时其中的 moc/rcc 生成文件会进入
    discover 的候选列表，rename 的固定排除必须与 discover 口径一致。
    """

    def test_test_project_build_dir_is_excluded_from_scope(self):
        source = self._write("src/main.cpp",
                             "#include \"gen.h\"\nint main() { return 0; }\n")
        generated = self._write("build/standardize-tests/moc_gen.cpp",
                                "// generated\n")
        database = self.root / "build" / "standardize"
        database.mkdir(parents=True)
        (database / "compile_commands.json").write_text(
            json.dumps([{
                "directory": str(database),
                "file": "../../src/main.cpp",
                "arguments": ["g++", "-c", "../../src/main.cpp"],
            }]), encoding="utf-8")
        cfg = {
            "root": str(self.root),
            "paths": [str(self.root)],
            "exclude": [],
            "build_dir": str(database),
            "stage_dir": str(self.root / ".standardize"),
            "test_project": {
                "build_dir": str(self.root / "build"
                                 / "standardize-tests"),
            },
        }
        built = scope.build_scope(cfg, [source, generated], str(database))
        real = {os.path.realpath(item) for item in built.files}
        self.assertIn(os.path.realpath(source), real)
        self.assertNotIn(os.path.realpath(generated), real)
        self.assertEqual(built.uncovered, [])


class TestHeaderFilter(RenameTestCase):
    """header-filter 放行全部头文件，作用域交给合并/重检的 realpath 判定。"""

    def test_relative_spellings_are_not_filtered_out(self):
        # S4：clang-tidy 报的头文件路径可能是相对条目 directory 的拼写
        # （../src/common.h），绝对路径正则永远匹配不到，诊断在 clang-tidy
        # 端就被丢弃。统一放行，越界由合并阶段/重检按 realpath 收敛。
        directory = self.root / "src"
        directory.mkdir()
        file_path = self._write("main.cpp", "")
        self.assertEqual(scope._header_filter([str(directory)]), ".*")
        self.assertEqual(scope._header_filter([file_path]), ".*")

    def test_build_scope_uses_unfiltered_header_regex(self):
        # 相对 file 的编译数据库：作用域照常解析出 TU，header-filter 必须
        # 放行 clang-tidy 的相对拼写，否则头文件改名静默漏掉。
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
        self.assertEqual(built.header_filter, ".*")

    def test_excluded_directories_are_not_in_scope(self):
        matcher = ExcludeMatcher(str(self.root), ["third_party"],
                                 component_names=True)
        scope_obj = scope.Scope(
            str(self.root), [], set(), "", [], set(), matcher, [])
        self.assertTrue(scope_obj.excluded(str(self.root / "third_party" / "a.h")))
        self.assertFalse(scope_obj.excluded(str(self.root / "src" / "a.cpp")))


class TestVerifyHelpers(RenameTestCase):
    """判卷辅助：命名告警行解析与 config-file 口径。"""

    def test_naming_warning_regex(self):
        line = ("/p/src/a.cpp:12:5: warning: invalid case style for member "
                "'m_x' [readability-identifier-naming]")
        match = verify._NAMING_WARNING.match(line)
        self.assertIsNotNone(match)
        self.assertEqual(match.group("file"), "/p/src/a.cpp")
        self.assertEqual(match.group("line"), "12")

    def test_naming_warning_regex_accepts_warnings_as_errors(self):
        """V8：升级后的诊断是 ``error:`` + ``,-warnings-as-errors`` 后缀。"""
        for line in (
                "/p/src/a.cpp:12:5: error: invalid case style for member "
                "'m_x' [readability-identifier-naming,"
                "-warnings-as-errors]",
                "/p/src/a.cpp:12:5: warning: invalid case style for member "
                "'m_x' [readability-identifier-naming,-warnings-as-errors]"):
            with self.subTest(line=line):
                match = verify._NAMING_WARNING.match(line)
                self.assertIsNotNone(match)
                self.assertEqual(match.group("file"), "/p/src/a.cpp")
                self.assertEqual(match.group("column"), "5")

    def test_run_tidy_passes_explicit_config_file(self):
        """M1：判卷与导出/派生配置必须用同一份 --config-file。"""
        from tests.support.ci.fakes import FakeTool
        tool = FakeTool(str(self.root), name="clang-tidy")
        config = self._write("tools/checks.yaml", "Checks: '-*'\n")
        tu = self._write("src/a.cpp", "int a;\n")
        verify._run_tidy(tool.path, str(self.root), ".*", tu,
                         config_file=config)
        arguments = [json.loads(line) for line in
                     Path(tool.calls_path).read_text(
                         encoding="utf-8").splitlines() if line.strip()]
        self.assertIn("--config-file=" + config, arguments[0])



class TestRenameDiff(RenameTestCase):
    """rename.diff 复用普通模式的 diff 渲染（含 No newline 标记）。"""

    def test_no_newline_at_end_of_file_is_marked(self):
        # S14：源文件末尾没有换行时，diff 必须写 ``\ No newline at end of
        # file``，否则 patch 会凭空补一个换行，与真实 apply 结果不一致。
        from cxx_tools.standardize.rename import driver
        source = self._write("src/a.cpp", "int old_name;")
        cfg = {"root": str(self.root),
               "diff": str(self.root / "reports" / "x.diff")}
        path = driver._display_diff(
            cfg, {str(source): b"int t_name;"}, lambda item: b"int old_name;")
        with open(path, encoding="utf-8") as stream:
            body = stream.read()
        self.assertIn("--- a/src/a.cpp", body)
        self.assertIn("+++ b/src/a.cpp", body)
        self.assertEqual(body.count("\\ No newline at end of file"), 2)

    def test_display_diff_refuses_to_truncate_user_file(self):
        """rename.diff 与普通 diff 走同一份覆盖保护。"""
        from cxx_tools.standardize.rename import driver
        source = self._write("src/a.cpp", "int old_name;")
        reports = self.root / "reports"
        reports.mkdir()
        target = reports / "rename.diff"
        original = "user notes\n"
        target.write_text(original, encoding="utf-8")
        cfg = {"root": str(self.root), "diff": str(reports / "x.diff")}
        with self.assertRaises(ConfigError) as caught:
            driver._display_diff(
                cfg, {str(source): b"int t_name;"},
                lambda item: b"int old_name;")
        self.assertIn("must not overwrite", str(caught.exception))
        self.assertEqual(target.read_text(encoding="utf-8"), original)


class TestUncoveredRepairHint(RenameTestCase):
    """H2S-06：未覆盖文件可能被编译门禁补改，措辞与 dry-run 提示都要如实。"""

    def _scope_with_uncovered(self, uncovered):
        matcher = ExcludeMatcher(str(self.root), [], component_names=True)
        return scope.Scope(
            str(self.root), [str(self.root / "src" / "a.cpp")],
            {os.path.realpath(str(self.root / "src" / "a.cpp"))},
            ".*", list(uncovered), set(), matcher, [], database=None)

    def _plan(self, names):
        from cxx_tools.standardize.rename import edits
        plan = edits.Plan()
        plan.renames = {name: "t_" + name for name in names}
        return plan

    def test_scope_wording_mentions_compile_gate_repairs(self):
        from contextlib import redirect_stdout
        import io as io_module
        from cxx_tools.standardize.rename import driver
        scope_obj = self._scope_with_uncovered(["src/b.cpp"])
        buffer = io_module.StringIO()
        with redirect_stdout(buffer):
            driver._print_scope(scope_obj)
        output = buffer.getvalue()
        self.assertNotIn("left untouched", output)
        self.assertIn("compile-gate repairs may still patch them", output)

    def test_uncovered_old_name_counts_as_possible_repair(self):
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int main() {}\n")
        uncovered = self._write(
            "src/b.cpp", "int other() { Common c; return c.v_count; }\n")
        scope_obj = self._scope_with_uncovered(["src/b.cpp"])
        plan = self._plan(["v_count"])
        hits = driver._uncovered_repair_hits(
            scope_obj, plan, opened)
        self.assertEqual(hits, [("src/b.cpp", 1)])
        self.assertTrue(uncovered)

    def test_hint_names_file_and_repair_count(self):
        from contextlib import redirect_stdout
        import io as io_module
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int main() {}\n")
        self._write("src/b.cpp", "int f() { return v_count; }\n")
        scope_obj = self._scope_with_uncovered(["src/b.cpp"])
        plan = self._plan(["v_count"])
        buffer = io_module.StringIO()
        with redirect_stdout(buffer):
            driver._print_uncovered_repair_hint(
                scope_obj, plan, opened)
        output = buffer.getvalue()
        self.assertIn("may require 1 repair edit(s) after apply", output)
        self.assertIn("src/b.cpp", output)

    def test_no_hint_without_old_names_in_uncovered_files(self):
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "int main() {}\n")
        self._write("src/b.cpp", "int f() { return 0; }\n")
        scope_obj = self._scope_with_uncovered(["src/b.cpp"])
        plan = self._plan(["v_count"])
        self.assertEqual(
            driver._uncovered_repair_hits(
                scope_obj, plan, opened),
            [])


class TestPlanGapHint(RenameTestCase):
    """覆盖文件里计划改不掉的旧名也要进 dry-run，不能只报未覆盖文件。

    singleproc 的 ``detail::Doorbell *`` 在编译数据库内、却不在 clang-tidy
    fix-it 计划里；dry-run 一句没提，apply 之后才由编译门禁报
    ``expected type-specifier``——dry-run 给了一个比实际乐观的承诺。
    """

    def _scope(self, covered, uncovered):
        matcher = ExcludeMatcher(str(self.root), [], component_names=True)
        return scope.Scope(
            str(self.root), [str(self.root / "src" / "a.cpp")],
            set(os.path.realpath(str(self.root / item)) for item in covered),
            ".*", list(uncovered), set(), matcher, [], database=None)

    def _plan(self, names):
        from cxx_tools.standardize.rename import edits
        plan = edits.Plan()
        plan.renames = dict((name, name.lower()) for name in names)
        return plan

    def _hits(self, scope_obj, plan, changes):
        from cxx_tools.standardize.rename import driver
        return driver._plan_gap_hits(
            scope_obj, plan, changes, opened)

    def test_unplanned_reference_in_covered_file_is_reported(self):
        self._write("src/a.cpp",
                    "// Doorbell 的旧注释\nvoid f(detail::Doorbell *p);\n")
        self._write("src/c.cpp", "struct doorbell g;\n")
        scope_obj = self._scope(["src/a.cpp", "src/c.cpp"], ["src/b.cpp"])
        # 注释里的旧名不算：只有真代码里的引用才是计划缺口。
        # display 路径用平台原生分隔符（Windows 是反斜杠）。
        self.assertEqual(
            self._hits(scope_obj, self._plan(["Doorbell"]), {}),
            [(os.path.normpath("src/a.cpp"), 1)])

    def test_planned_file_is_not_reported(self):
        original = self._write("src/c.cpp", "struct Doorbell g;\n")
        changes = {os.path.realpath(original): b"struct doorbell g;\n"}
        scope_obj = self._scope(["src/c.cpp"], [])
        self.assertEqual(
            self._hits(scope_obj, self._plan(["Doorbell"]), changes), [])

    def test_uncovered_file_is_left_to_the_other_hint(self):
        self._write("src/a.cpp", "int main() {}\n")
        self._write("src/b.cpp", "void f(Doorbell *p);\n")
        scope_obj = self._scope(["src/a.cpp", "src/b.cpp"], ["src/b.cpp"])
        self.assertEqual(
            self._hits(scope_obj, self._plan(["Doorbell"]), {}), [])

    def test_hint_text_says_the_gate_only_patches_compiled_files(self):
        from contextlib import redirect_stdout
        import io as io_module
        from cxx_tools.standardize.rename import driver
        self._write("src/a.cpp", "void f(Doorbell *p);\n")
        scope_obj = self._scope(["src/a.cpp"], [])
        buffer = io_module.StringIO()
        with redirect_stdout(buffer):
            driver._print_plan_gap_hint(
                scope_obj, self._plan(["Doorbell"]), {},
                opened)
        output = buffer.getvalue()
        self.assertIn("the plan does not cover", output)
        self.assertIn("not in plan: {0} (1)".format(
            os.path.normpath("src/a.cpp")), output)


class TestSilentExportWarning(RenameTestCase):
    """S11：配置有命名规则但导出 0 修复时要告警。"""

    _DUMP = ("CheckOptions:\n"
             "  readability-identifier-naming.MemberPrefix: 't_'\n")

    def _warning(self, raw, dump_cache):
        import io
        from contextlib import redirect_stdout
        from cxx_tools.standardize.rename import driver
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            driver._warn_silent_export(raw, dump_cache)
        return buffer.getvalue()

    def test_warns_when_rules_configured_but_no_fix(self):
        warning = self._warning([], {".": self._DUMP})
        self.assertIn("exported 0 fix", warning)
        self.assertIn("macro", warning)

    def test_no_warning_without_rules(self):
        self.assertEqual(self._warning([], {".": "CheckOptions:\n"}), "")
        self.assertEqual(self._warning([], None), "")

    def test_no_warning_when_fixes_exist(self):
        from cxx_tools.standardize.rename import export
        fix = export.RawFix("member", "a.cpp", 0, 3, "t_x", "a.cpp")
        self.assertEqual(self._warning([fix], {".": self._DUMP}), "")


if __name__ == "__main__":
    unittest.main()
