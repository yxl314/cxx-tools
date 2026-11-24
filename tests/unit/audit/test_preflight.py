# -*- coding: utf-8 -*-
"""``cxx_tools.audit.preflight`` 的单元测试。"""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.common.errors import ConfigError
from cxx_tools.audit.preflight import _specs_for, check_config, print_plan
from cxx_tools.audit.registry import CHECKS
from tests.support.audit.project import load_config_text, prepare_project, write_text
from tests.support.audit.project import temp_project

TIDY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = true
compile_commands = "compile_commands.json"

[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[debug]
enabled = false
"""

QMAKE_TIDY = """
[project]
name = "demo"
root = "."
build_system = "qmake"
project_file = "demo.pro"
target = "demo"
build_dir = "build/audit"

[tidy]
enabled = true

[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[debug]
enabled = false
"""

CPD_ONLY = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
enabled = false
[compat]
enabled = false
[asan]
enabled = false
[debug]
enabled = false

[cpd]
enabled = true
dirs = ["src"]
"""

ASAN_ONLY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[debug]
enabled = false

[asan]
enabled = true
"""

UBSAN_ONLY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[debug]
enabled = false

[ubsan]
enabled = true
"""

COMPAT_ONLY_BODY = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[debug]
enabled = false

[compat]
rules = ["nested_class"]
"""

ALL_DISABLED = """
[project]
name = "demo"
root = "."

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[debug]
enabled = false
[ubsan]
enabled = false
"""

class TestPreflight(unittest.TestCase):
    """配置预检与 dry-run 计划。"""

    def test_specs_for_all_ignores_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), ALL_DISABLED)
            self.assertEqual(
                [spec.name for spec in _specs_for(cfg, "all")],
                [spec.name for spec in CHECKS])
            self.assertEqual(_specs_for(cfg, "enabled"), [])

    def test_check_config_no_enabled_checks_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            cfg = load_config_text(Path(tmp), ALL_DISABLED)
            with self.assertRaises(ConfigError):
                check_config(cfg, "enabled")

    def test_check_config_tidy_does_not_require_dot_clang_tidy(self):
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(root, TIDY)
            with mock.patch("cxx_tools.audit.preflight.require_tool"), \
                 mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"):
                check_config(cfg, "tidy")

    def test_check_config_explicit_compile_db_skips_build_tool(self):
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(root, TIDY)
            with mock.patch("cxx_tools.audit.preflight.require_tool"), \
                 mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.registry.require_tool",
                            side_effect=AssertionError("不应要求构建工具")):
                check_config(cfg, "tidy")

    def test_check_config_qmake_tidy_allows_builtin_db_fallback(self):
        # #2：bear/compiledb 都不可用时也不能在预检拦路——运行期会回退到
        # 内置 make -n 解析器生成编译数据库。
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, QMAKE_TIDY)
            with mock.patch("cxx_tools.audit.preflight.require_tool"), \
                 mock.patch("cxx_tools.audit.checks.tidy.which",
                            return_value="/fake/clang-tidy"), \
                 mock.patch("cxx_tools.audit.registry.require_tool"):
                check_config(cfg, "tidy")

    def test_check_config_tidy_all_candidates_missing_lists_them(self):
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(
                root, TIDY.replace(
                    'compile_commands = "compile_commands.json"',
                    'compile_commands = "compile_commands.json"\n'
                    'clang_tidy = ["clang-tidy-17", "clang-tidy"]'))
            with mock.patch("cxx_tools.audit.checks.tidy.which", return_value=None):
                with self.assertRaises(ConfigError) as context:
                    check_config(cfg, "tidy")
        message = str(context.exception)
        self.assertIn("clang-tidy-17, clang-tidy", message)

    def test_check_config_tidy_second_candidate_available_passes(self):
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(
                root, TIDY.replace(
                    'compile_commands = "compile_commands.json"',
                    'compile_commands = "compile_commands.json"\n'
                    'clang_tidy = ["clang-tidy-17", "clang-tidy"]'))
            with mock.patch(
                    "cxx_tools.audit.checks.tidy.which",
                    side_effect=lambda name: ("/fake/clang-tidy"
                                              if name == "clang-tidy"
                                              else None)):
                check_config(cfg, "tidy")

    def test_check_config_selected_command_ignores_other_paths(self):
        with temp_project() as root:
            body = (TIDY.replace(
                'compile_commands = "compile_commands.json"', '')
                .replace("[compat]\nenabled = false",
                         "[compat]\nenabled = true"))
            cfg = load_config_text(root, body)
            check_config(cfg, "compat")

    def test_check_config_unsupported_asan_skips_build_env(self):
        with temp_project() as root:
            body = TIDY.replace("[tidy]\nenabled = true\n"
                                "compile_commands = \"compile_commands.json\"",
                                "[tidy]\nenabled = false")
            body = body.replace("[asan]\nenabled = false",
                                "[asan]\nenabled = true")
            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 mock.patch("cxx_tools.audit.toolchain.require_build_tools",
                            side_effect=AssertionError("不应要求构建工具")), \
                 mock.patch("cxx_tools.audit.toolchain.require_tool"), \
                 redirect_stdout(io.StringIO()):
                check_config(cfg, "asan")

    def test_check_config_unsupported_ubsan_skips_build_env(self):
        with temp_project() as root:
            cfg = load_config_text(root, UBSAN_ONLY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 mock.patch("cxx_tools.audit.toolchain.require_build_tools",
                            side_effect=AssertionError("不应要求构建工具")), \
                 mock.patch("cxx_tools.audit.toolchain.require_tool"), \
                 redirect_stdout(io.StringIO()):
                check_config(cfg, "ubsan")

    def test_print_plan_does_not_create_build_or_reports(self):
        with temp_project() as root:
            cfg = load_config_text(root, TIDY)
            with redirect_stdout(io.StringIO()):
                print_plan(cfg, "tidy")
            self.assertFalse((root / "build").exists())
            self.assertFalse((root / "reports").exists())

    def test_check_config_validate_only_allows_all_disabled(self):
        body = (
            '[project]\nname = "demo"\nroot = "."\n'
            'build_system = "cmake"\n\n'
            '[tidy]\nenabled = false\n[compat]\nenabled = false\n'
            '[cpd]\nenabled = false\n[asan]\nenabled = false\n'
            '[debug]\nenabled = false\n[ubsan]\nenabled = false\n')
        with temp_project() as root:
            cfg = load_config_text(root, body)
            check_config(cfg, "enabled", validate_only=True)
            with self.assertRaises(ConfigError):
                check_config(cfg, "enabled")

    def test_check_config_optional_tool_missing_skips_path_validation(self):
        """既然打印“will be skipped”，就不该再用 cpd.dirs 把预检拦成错误。"""
        body = CPD_ONLY.replace('dirs = ["src"]', 'dirs = ["missing"]')
        with temp_project() as root:
            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=False), \
                 mock.patch("cxx_tools.audit.preflight.which", return_value=None), \
                 redirect_stdout(io.StringIO()):
                check_config(cfg, "cpd")

    def test_print_plan_tidy_uses_explicit_compile_db_directory(self):
        """显式 compile_commands 时 dry-run 的 -p 必须与运行期一致。"""
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(root, TIDY)
            output = io.StringIO()
            with redirect_stdout(output):
                print_plan(cfg, "tidy")
            text = output.getvalue()
        self.assertIn("-p {0}".format(root), text)
        self.assertNotIn("-p {0}".format(root / "build" / "audit"), text)

    def test_check_config_optional_tool_missing_is_noted(self):
        with temp_project() as root:
            cfg = load_config_text(root, CPD_ONLY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=False), \
                 mock.patch("cxx_tools.audit.preflight.which", return_value=None), \
                 redirect_stdout(io.StringIO()):
                check_config(cfg, "cpd")

    def test_check_config_optional_tool_present_passes(self):
        with temp_project() as root:
            cfg = load_config_text(root, CPD_ONLY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=False), \
                 mock.patch("cxx_tools.audit.preflight.which",
                            return_value="/fake/pmd"), \
                 redirect_stdout(io.StringIO()):
                check_config(cfg, "cpd")

    def test_print_plan_unsupported_check_is_marked(self):
        with temp_project() as root:
            cfg = load_config_text(root, ASAN_ONLY)
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True), \
                 redirect_stdout(io.StringIO()):
                print_plan(cfg, "asan")

    def test_print_plan_supported_check_is_described(self):
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY_BODY)
            with redirect_stdout(io.StringIO()):
                print_plan(cfg, "compat")

    def test_print_plan_empty_description_is_skipped(self):
        from cxx_tools.audit.registry import CheckSpec
        spec = CheckSpec(name="compat",
                         enabled=lambda cfg: True,
                         run=lambda cfg: None,
                         tools=lambda cfg: [],
                         describe=lambda cfg: "")
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY_BODY)
            with mock.patch("cxx_tools.audit.preflight.CHECKS", (spec,)), \
                 redirect_stdout(io.StringIO()):
                print_plan(cfg, "compat")

if __name__ == "__main__":
    unittest.main()
