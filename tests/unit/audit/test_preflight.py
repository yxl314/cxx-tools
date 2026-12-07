# -*- coding: utf-8 -*-
"""``cxx_tools.audit.preflight`` 的单元测试。"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.common.errors import ConfigError
from cxx_tools.audit.preflight import check_config, print_plan
from tests.support.audit.project import load_config_text, write_text
from tests.support.audit.project import temp_project

TIDY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
compile_commands = "compile_commands.json"

[compat]
[cpd]
[asan]
[debug]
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

[compat]
[cpd]
[asan]
[debug]
"""

CPD_ONLY = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[compat]
[asan]
[debug]

[cpd]
dirs = ["src"]
"""

ASAN_ONLY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[debug]

[asan]
"""

UBSAN_ONLY = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[asan]
[debug]

[ubsan]
"""

COMPAT_ONLY_BODY = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[cpd]
[asan]
[debug]

[compat]
rules = ["nested_class"]
"""

class TestPreflight(unittest.TestCase):
    """配置预检与 dry-run 计划。"""

    def test_check_config_tidy_does_not_require_dot_clang_tidy(self):
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(root, TIDY)
            with mock.patch("cxx_tools.audit.preflight.require_tool"), \
                 mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"):
                check_config(cfg, "tidy")

    def test_check_config_explicit_compile_db_skips_build_tool(self):
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(root, TIDY)
            with mock.patch("cxx_tools.audit.preflight.require_tool"), \
                 mock.patch("cxx_tools.common.tools.which",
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
                 mock.patch("cxx_tools.common.tools.which",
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
            with mock.patch("cxx_tools.common.tools.which", return_value=None):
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
                    "cxx_tools.common.tools.which",
                    side_effect=lambda name: ("/fake/clang-tidy"
                                              if name == "clang-tidy"
                                              else None)):
                check_config(cfg, "tidy")

    def test_check_config_selected_command_ignores_other_paths(self):
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY_BODY)
            check_config(cfg, "compat")

    def test_check_config_unsupported_asan_skips_build_env(self):
        with temp_project() as root:
            cfg = load_config_text(root, ASAN_ONLY)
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
                         run=lambda cfg: None,
                         tools=lambda cfg: [],
                         describe=lambda cfg: "")
        with temp_project() as root:
            cfg = load_config_text(root, COMPAT_ONLY_BODY)
            with mock.patch("cxx_tools.audit.registry.CHECKS", (spec,)), \
                 redirect_stdout(io.StringIO()):
                print_plan(cfg, "compat")


class TestPreflightReportPaths(unittest.TestCase):
    """--check-config 与运行期对报告路径的校验一致（bug-hunt P2-6）。"""

    def test_compat_report_that_is_existing_file_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, COMPAT_ONLY_BODY.replace(
                    'rules = ["nested_class"]',
                    'rules = ["nested_class"]\n'
                    'report = "src/a.cpp/compat.txt"'))
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "compat")
        self.assertIn("compat.report", str(context.exception))

    def test_tidy_report_parent_that_is_file_is_config_error(self):
        with temp_project() as root:
            write_text(root / "compile_commands.json", "[]\n")
            cfg = load_config_text(
                root, TIDY.replace(
                    'compile_commands = "compile_commands.json"',
                    'compile_commands = "compile_commands.json"\n'
                    'report = "src/a.cpp/clang-tidy.txt"'))
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 self.assertRaises(ConfigError) as context:
                check_config(cfg, "tidy")
        self.assertIn("tidy.report", str(context.exception))

    def test_explicit_db_missing_external_include_gets_vulkan_hint(self):
        # 显式数据库保持严格校验；Windows Qt/qmake 的 -I/include 常见来源
        # 要有可操作提示（bug-hunt A-4）。
        with temp_project() as root:
            entry = [{
                "directory": str(root),
                "file": str(root / "src" / "a.cpp"),
                "command": "c++ -IC:/include -c src/a.cpp",
            }]
            write_text(root / "compile_commands.json", json.dumps(entry))
            cfg = load_config_text(root, TIDY)
            with mock.patch("cxx_tools.common.tools.which",
                            return_value="/fake/clang-tidy"), \
                 self.assertRaises(ConfigError) as context:
                check_config(cfg, "tidy")
        message = str(context.exception)
        self.assertIn("-I/-isystem 目录不存在", message)
        self.assertIn("VULKAN_SDK", message)

    def test_cpd_report_that_is_existing_file_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, CPD_ONLY.replace(
                    'dirs = ["src"]',
                    'dirs = ["src"]\n'
                    'report = "src/a.cpp/cpd.txt"'))
            with mock.patch(
                    "cxx_tools.audit.preflight.which",
                    return_value="/fake/pmd"), \
                 mock.patch("cxx_tools.audit.registry.cpd_missing_tool",
                            return_value=None), \
                 redirect_stdout(io.StringIO()), \
                 self.assertRaises(ConfigError) as context:
                check_config(cfg, "cpd")
        self.assertIn("cpd.report", str(context.exception))

    def test_reports_dir_that_is_existing_file_is_config_error(self):
        with temp_project() as root:
            body = COMPAT_ONLY_BODY.replace(
                '[project]\nname = "demo"',
                '[reports]\ndir = "src/a.cpp"\n\n[project]\nname = "demo"')
            cfg = load_config_text(root, body)
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "compat")
        self.assertIn("reports.dir", str(context.exception))

    @unittest.skipIf(
        os.name == "nt",
        "平台不适用: Windows 上 asan/ubsan 整体 SKIPPED，预检不校验构建路径")
    def test_asan_output_that_is_existing_directory_is_config_error(self):
        with temp_project() as root:
            (root / "out").mkdir()
            cfg = load_config_text(
                root, ASAN_ONLY + '\noutput = "out"\n')
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "asan")
        self.assertIn("asan.output", str(context.exception))

    def test_valid_report_paths_pass(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, COMPAT_ONLY_BODY.replace(
                    'rules = ["nested_class"]',
                    'rules = ["nested_class"]\n'
                    'report = "artifacts/compat/report.txt"'))
            check_config(cfg, "compat")

class TestPreflightWriteBoundary(unittest.TestCase):
    """--check-config 必须拦下越界/覆盖源码的报告与产物路径（bug-hunt NA-1）。"""

    def test_compat_report_parent_escape_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, COMPAT_ONLY_BODY.replace(
                    'rules = ["nested_class"]',
                    'rules = ["nested_class"]\n'
                    'report = "../escape.txt"'))
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "compat")
        self.assertIn("outside project root", str(context.exception))

    def test_compat_report_absolute_outside_is_config_error(self):
        absolute = (Path(tempfile.gettempdir()) / "abs-escape.txt").as_posix()
        with temp_project() as root:
            cfg = load_config_text(
                root, COMPAT_ONLY_BODY.replace(
                    'rules = ["nested_class"]',
                    'rules = ["nested_class"]\n'
                    'report = "{0}"'.format(absolute)))
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "compat")
        self.assertIn("outside project root", str(context.exception))

    def test_compat_report_overwriting_source_is_config_error(self):
        # 破坏性配置：报告指向已有源码，运行期会把源码覆盖成报告。
        with temp_project() as root:
            cfg = load_config_text(
                root, COMPAT_ONLY_BODY.replace(
                    'rules = ["nested_class"]',
                    'rules = ["nested_class"]\n'
                    'report = "src/a.cpp"'))
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "compat")
        self.assertIn("must not overwrite", str(context.exception))

    def test_reports_dir_parent_escape_is_config_error(self):
        body = COMPAT_ONLY_BODY.replace(
            '[project]\nname = "demo"',
            '[reports]\ndir = "../escape-reports"\n\n[project]\nname = "demo"')
        with temp_project() as root:
            cfg = load_config_text(root, body)
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "compat")
        self.assertIn("outside project root", str(context.exception))

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_reports_dir_symlink_escape_is_config_error(self):
        with temp_project() as root:
            outside = root.parent / "audit-outside-reports-dir"
            outside.mkdir(exist_ok=True)
            try:
                (root / "reports").symlink_to(outside, target_is_directory=True)
                cfg = load_config_text(root, COMPAT_ONLY_BODY)
                with self.assertRaises(ConfigError) as context:
                    check_config(cfg, "compat")
                self.assertIn("outside project root", str(context.exception))
            finally:
                outside.rmdir()

    @unittest.skipIf(
        os.name == "nt",
        "平台不适用: Windows 上 asan/ubsan 整体 SKIPPED，预检不校验构建路径")
    def test_asan_output_parent_escape_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(root, ASAN_ONLY + '\noutput = "../asan-bin"\n')
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "asan")
        self.assertIn("outside project root", str(context.exception))

    @unittest.skipIf(
        os.name == "nt",
        "平台不适用: Windows 上 asan/ubsan 整体 SKIPPED，预检不校验构建路径")
    def test_asan_output_overwriting_source_is_config_error(self):
        with temp_project() as root:
            cfg = load_config_text(root, ASAN_ONLY + '\noutput = "src/a.cpp"\n')
            with self.assertRaises(ConfigError) as context:
                check_config(cfg, "asan")
        self.assertIn("must not overwrite", str(context.exception))

    def test_in_root_report_paths_still_pass(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, COMPAT_ONLY_BODY.replace(
                    'rules = ["nested_class"]',
                    'rules = ["nested_class"]\n'
                    'report = "reports/deep/compat.txt"'))
            check_config(cfg, "compat")


if __name__ == "__main__":
    unittest.main()
