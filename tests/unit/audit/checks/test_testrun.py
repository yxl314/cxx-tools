# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.testrun`` 的单元测试。

外部命令全部用替身：构建用 mock 的 ``Builder.build_tests``，测试程序用临时
目录里的假脚本，不启动真实 cmake/qmake/编译器。
"""

import os
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.audit.build import BuildStep, TestBuildResult
from cxx_tools.audit.checks.testrun import (DEFAULT_ASAN_OPTIONS,
                                            DEFAULT_UBSAN_OPTIONS, TestRun,
                                            check_name, default_cwd,
                                            expand_executables, render_report,
                                            report_path, run_test_check,
                                            test_env, test_skip_reason)
from cxx_tools.audit.errors import BuildError
from cxx_tools.audit.registry import select_checks
from cxx_tools.common.process import CommandResult
from tests.support.audit.fakes import write_fake_tool
from tests.support.audit.project import load_config_text, write_text
from tests.support.audit.project import temp_project

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[compat]
[cpd]
[asan]
[ubsan]
[debug]
"""

QTEST = BASE + """
[test]
framework = "qtest"
executables = ["tst_*"]
"""

QTEST_ENV = BASE + """
[test]
framework = "qtest"
executables = ["tst_*"]
env = { ASAN_OPTIONS = "custom=1" }
"""

CTEST = BASE + """
[test]
framework = "ctest"
args = ["-j2"]
"""

CUSTOM = BASE + """
[test]
framework = "custom"
commands = [["tool-a", "--x"], "tool-b --y"]
"""

NONE = BASE + """
[test]
framework = "none"
"""

CUSTOM_REPORT = QTEST + """
report_asan = "logs/asan-run.txt"
report_ubsan = "logs/ubsan-run.txt"
"""


def _spec(name):
    """按名字从注册表取一项检查。"""
    return select_checks([name])[0]


def _fake_binary(directory, name, body):
    """在（可能不存在的）目录里写一个可执行的假测试程序。"""
    Path(directory).mkdir(parents=True, exist_ok=True)
    return write_fake_tool(Path(directory), name, body)


def _build_result(root, kind="asan", layout="main", build_system="cmake",
                  build_dir=None, steps=None):
    """构造一个测试构建记录。"""
    if build_dir is None:
        build_dir = root / "build" / kind
    return TestBuildResult(
        build_dir=build_dir, layout=layout,
        build_system=build_system,
        project_file=root / "CMakeLists.txt",
        steps=steps or [])


def _run_with_build(cfg, kind, build):
    """mock Builder.build_tests 后执行测试检查。"""
    with mock.patch("cxx_tools.audit.checks.testrun.Builder") as builder:
        builder.return_value.build_tests.return_value = build
        return run_test_check(cfg, kind)


def _read(root, name):
    """读取报告文本。"""
    return (root / "reports" / name).read_text(encoding="utf-8")


class TestSkip(unittest.TestCase):
    """没有测试配置/平台不支持时只记 SKIPPED。"""

    def test_no_test_section_is_skipped_without_build_or_report(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            with mock.patch(
                    "cxx_tools.audit.checks.testrun.Builder") as builder:
                result = run_test_check(cfg, "asan")
                builder.assert_not_called()
        self.assertTrue(result.skipped)
        self.assertFalse(result.ok)
        self.assertIn("[test]", result.skip_reason)
        self.assertFalse((root / "reports" / "test-asan.txt").exists())

    def test_framework_none_is_skipped(self):
        with temp_project() as root:
            cfg = load_config_text(root, NONE)
            result = run_test_check(cfg, "ubsan")
        self.assertTrue(result.skipped)
        self.assertIn("none", result.skip_reason)

    def test_windows_is_skipped_before_build(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            with mock.patch("cxx_tools.common.host.is_windows",
                            return_value=True), \
                 mock.patch("cxx_tools.audit.checks.testrun.Builder") as builder:
                result = run_test_check(cfg, "asan")
                builder.assert_not_called()
        self.assertTrue(result.skipped)
        self.assertIn("Windows", result.skip_reason)

    def test_test_skip_reason_reports_config_problem(self):
        with temp_project() as root:
            self.assertIn("[test]", test_skip_reason(load_config_text(root, BASE)))
            self.assertIsNone(test_skip_reason(load_config_text(root, QTEST)))


@unittest.skipIf(os.name == "nt",
                 "平台不适用: Windows 上 asan/ubsan 测试检查先 SKIPPED")
class TestBuildFailure(unittest.TestCase):
    """测试构建失败按构建错误记账（退出码 2）并写报告。"""

    def test_build_error_sets_build_error_and_writes_report(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            message = ("cmake 配置（asan 测试）失败（退出码 1）：\n"
                       "命令: cmake -S . -B build/asan\n"
                       "目录: /tmp/project\nboom")
            with mock.patch(
                    "cxx_tools.audit.checks.testrun.Builder") as builder:
                builder.return_value.build_tests.side_effect = BuildError(
                    message)
                result = run_test_check(cfg, "asan")
            self.assertFalse(result.ok)
            self.assertTrue(result.build_error)
            report = _read(root, "test-asan.txt")
        self.assertIn("构建失败", report)
        self.assertIn("命令: cmake -S . -B build/asan", report)
        self.assertIn("boom", report)


@unittest.skipIf(os.name == "nt",
                 "平台不适用: 假测试程序用 POSIX sh 脚本实现")
class TestQtestRun(unittest.TestCase):
    """qtest/gtest：展开测试程序、设置 sanitizer 环境、写运行报告。"""

    def test_pass_writes_report_with_command_cwd_exit_and_env(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            build_dir = root / "build" / "asan"
            _fake_binary(
                build_dir, "tst_a",
                'echo "ASAN_OPTIONS=$ASAN_OPTIONS"\n'
                'echo "QT_QPA_PLATFORM=$QT_QPA_PLATFORM"\nexit 0\n')
            result = _run_with_build(cfg, "asan", _build_result(root))
            report = _read(root, "test-asan.txt")
        self.assertTrue(result.ok)
        self.assertFalse(result.build_error)
        self.assertIn("命令:", report)
        self.assertIn("cwd: {0}".format(root), report)
        self.assertIn("退出码: 0", report)
        self.assertIn("ASAN_OPTIONS=" + DEFAULT_ASAN_OPTIONS, report)
        self.assertIn("QT_QPA_PLATFORM=offscreen", report)

    def test_user_env_overrides_default_asan_options(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST_ENV)
            _fake_binary(root / "build" / "asan", "tst_a",
                            'echo "ASAN_OPTIONS=$ASAN_OPTIONS"\nexit 0\n')
            _run_with_build(cfg, "asan", _build_result(root))
            report = _read(root, "test-asan.txt")
        self.assertIn("ASAN_OPTIONS=custom=1", report)
        self.assertNotIn(DEFAULT_ASAN_OPTIONS, report)

    def test_failure_report_contains_failure_and_sanitizer_output(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            _fake_binary(
                root / "build" / "asan", "tst_a",
                'echo "FAIL!  : testFoo() compared values" >&2\n'
                'echo "ERROR: AddressSanitizer: heap-use-after-free" >&2\n'
                'echo "SUMMARY: AddressSanitizer: heap-use-after-free" >&2\n'
                'exit 1\n')
            result = _run_with_build(cfg, "asan", _build_result(root))
            report = _read(root, "test-asan.txt")
        self.assertFalse(result.ok)
        self.assertIn("失败摘要", report)
        self.assertIn("Sanitizer 输出", report)
        self.assertIn("FAIL!  : testFoo() compared values", report)
        self.assertIn("ERROR: AddressSanitizer: heap-use-after-free", report)
        self.assertIn("退出码: 1", report)

    def test_missing_executable_is_failure_with_problem(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            result = _run_with_build(cfg, "asan", _build_result(root))
            report = _read(root, "test-asan.txt")
        self.assertFalse(result.ok)
        self.assertIn("测试程序不存在", report)
        self.assertIn("（没有执行任何测试命令）", report)

    def test_existing_executable_at_project_root_is_found(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            _fake_binary(root, "tst_root", "exit 0\n")
            result = _run_with_build(cfg, "asan", _build_result(root))
        self.assertTrue(result.ok)

    def test_ubsan_uses_ubsan_options_and_report(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            _fake_binary(root / "build" / "ubsan", "tst_a",
                            'echo "UBSAN_OPTIONS=$UBSAN_OPTIONS"\nexit 0\n')
            result = _run_with_build(
                cfg, "ubsan", _build_result(root, kind="ubsan"))
            report = _read(root, "test-ubsan.txt")
        self.assertTrue(result.ok)
        self.assertIn("UBSAN_OPTIONS=" + DEFAULT_UBSAN_OPTIONS, report)

    def test_standalone_test_project_uses_its_build_dir(self):
        body = QTEST + """
[test_project]
source_dir = "tests"
build_dir = "build/tests"
"""
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt", "project(tests CXX)\n")
            cfg = load_config_text(root, body)
            _fake_binary(root / "build" / "tests" / "asan", "tst_x",
                            "exit 0\n")
            build = _build_result(
                root, layout="test_project", build_dir=root / "build/tests/asan")
            result = _run_with_build(cfg, "asan", build)
            report = _read(root, "test-asan.txt")
        self.assertTrue(result.ok)
        self.assertIn("独立测试工程", report)
        self.assertIn("build/tests/asan", report)


@unittest.skipIf(os.name == "nt",
                 "平台不适用: Windows 上 asan/ubsan 测试检查先 SKIPPED")
class TestCtestRun(unittest.TestCase):
    """ctest 框架：命令构造、零用例判定。"""

    def test_command_uses_output_on_failure_args_and_build_dir_cwd(self):
        with temp_project() as root:
            cfg = load_config_text(root, CTEST)
            calls = []

            def fake_run(command, **kwargs):
                calls.append((command, kwargs.get("cwd")))
                return CommandResult(command, 0, "1/1 Test #1: ok", "", 0.0)

            with mock.patch("cxx_tools.audit.checks.testrun.run_command",
                            side_effect=fake_run):
                result = _run_with_build(cfg, "asan", _build_result(root))
        self.assertTrue(result.ok)
        self.assertEqual(calls, [(
            ["ctest", "--output-on-failure", "-j2"],
            root / "build" / "asan")])

    def test_no_tests_found_is_failure(self):
        with temp_project() as root:
            cfg = load_config_text(root, CTEST)
            with mock.patch(
                    "cxx_tools.audit.checks.testrun.run_command",
                    return_value=CommandResult(
                        ["ctest"], 0, "No tests were found!!!", "", 0.0)):
                result = _run_with_build(cfg, "asan", _build_result(root))
            report = _read(root, "test-asan.txt")
        self.assertFalse(result.ok)
        self.assertIn("ctest 没有找到任何测试", report)

    def test_no_tests_found_summary_line_is_not_duplicated(self):
        # 汇总里同一句"没有找到任何测试"只能出现一行（bug-hunt P3-2）。
        with temp_project() as root:
            cfg = load_config_text(root, CTEST)
            with mock.patch(
                    "cxx_tools.audit.checks.testrun.run_command",
                    return_value=CommandResult(
                        ["ctest"], 0, "No tests were found!!!", "", 0.0)):
                _run_with_build(cfg, "asan", _build_result(root))
            report = _read(root, "test-asan.txt")
        self.assertEqual(
            report.count("- ctest 没有找到任何测试（0 个用例）"), 1)

    def test_test_command_passes_project_timeout(self):
        # 挂起的测试命令不能永久阻塞 audit（bug-hunt P3-3）。
        with temp_project() as root:
            cfg = load_config_text(root, CTEST)
            calls = []

            def fake_run(command, **kwargs):
                calls.append(kwargs.get("timeout"))
                return CommandResult(command, 0, "1/1 Test #1: ok", "", 0.0)

            with mock.patch("cxx_tools.audit.checks.testrun.run_command",
                            side_effect=fake_run):
                _run_with_build(cfg, "asan", _build_result(root))
        self.assertEqual(calls, [cfg.project.timeout_sec])

    def test_ctest_not_found_in_tools_is_required_tool(self):
        with temp_project() as root:
            cfg = load_config_text(root, CTEST)
            tools = _spec("asan-test").tools(cfg)
        self.assertEqual([tool.name for tool in tools], ["ctest"])
        self.assertTrue(tools[0].required)


@unittest.skipIf(os.name == "nt",
                 "平台不适用: Windows 上 asan/ubsan 测试检查先 SKIPPED")
class TestCustomRun(unittest.TestCase):
    """custom 框架：逐条执行命令，字符串按平台规则拆分。"""

    def test_custom_commands_are_executed(self):
        with temp_project() as root:
            cfg = load_config_text(root, CUSTOM)
            calls = []

            def fake_run(command, **kwargs):
                calls.append((list(command), kwargs.get("cwd")))
                return CommandResult(command, 0, "ok", "", 0.0)

            with mock.patch("cxx_tools.audit.checks.testrun.run_command",
                            side_effect=fake_run):
                result = _run_with_build(cfg, "asan", _build_result(root))
            report = _read(root, "test-asan.txt")
        self.assertTrue(result.ok)
        self.assertEqual([item[0] for item in calls],
                         [["tool-a", "--x"], ["tool-b", "--y"]])
        self.assertTrue(all(item[1] == root for item in calls))
        self.assertIn("custom-1", report)
        self.assertIn("custom-2", report)

    def test_custom_explicit_cwd_is_used(self):
        with temp_project() as root:
            body = CUSTOM.replace(
                'commands = [["tool-a", "--x"], "tool-b --y"]',
                'cwd = "src"\ncommands = [["tool-a", "--x"], "tool-b --y"]')
            cfg = load_config_text(root, body)
            calls = []

            def fake_run(command, **kwargs):
                calls.append(kwargs.get("cwd"))
                return CommandResult(command, 0, "", "", 0.0)

            with mock.patch("cxx_tools.audit.checks.testrun.run_command",
                            side_effect=fake_run):
                result = _run_with_build(cfg, "asan", _build_result(root))
        self.assertTrue(result.ok)
        self.assertEqual(calls, [root / "src", root / "src"])


@unittest.skipIf(os.name == "nt",
                 "平台不适用: 假测试程序用 POSIX sh 脚本实现")
class TestReportPath(unittest.TestCase):
    """运行期报告写到配置的 report_asan/report_ubsan 路径。"""

    def test_pass_uses_custom_report_path(self):
        with temp_project() as root:
            cfg = load_config_text(root, CUSTOM_REPORT)
            _fake_binary(root / "build" / "asan", "tst_a", "exit 0\n")
            result = _run_with_build(cfg, "asan", _build_result(root))
            report = root / "logs" / "asan-run.txt"
            self.assertTrue(report.is_file())
            self.assertIn("ASan 测试运行报告",
                          report.read_text(encoding="utf-8"))
            self.assertFalse((root / "reports" / "test-asan.txt").exists())
        self.assertEqual(result.report, report)

    def test_ubsan_custom_path_is_used(self):
        with temp_project() as root:
            cfg = load_config_text(root, CUSTOM_REPORT)
            _fake_binary(root / "build" / "ubsan", "tst_a", "exit 0\n")
            result = _run_with_build(
                cfg, "ubsan", _build_result(root, kind="ubsan"))
            report = root / "logs" / "ubsan-run.txt"
            self.assertTrue(report.is_file())
        self.assertEqual(result.report, report)

    def test_test_failure_writes_configured_report(self):
        with temp_project() as root:
            cfg = load_config_text(root, CUSTOM_REPORT)
            _fake_binary(
                root / "build" / "asan", "tst_a",
                'echo "FAIL!  : boom" >&2\nexit 1\n')
            result = _run_with_build(cfg, "asan", _build_result(root))
            report = root / "logs" / "asan-run.txt"
            text = report.read_text(encoding="utf-8")
        self.assertFalse(result.ok)
        self.assertEqual(result.report, report)
        self.assertIn("失败摘要", text)
        self.assertIn("FAIL!  : boom", text)

    def test_build_failure_writes_configured_report(self):
        with temp_project() as root:
            cfg = load_config_text(root, CUSTOM_REPORT)
            with mock.patch(
                    "cxx_tools.audit.checks.testrun.Builder") as builder:
                builder.return_value.build_tests.side_effect = BuildError(
                    "cmake 配置（asan 测试）失败：boom")
                result = run_test_check(cfg, "asan")
            report = root / "logs" / "asan-run.txt"
            text = report.read_text(encoding="utf-8")
        self.assertTrue(result.build_error)
        self.assertEqual(result.report, report)
        self.assertIn("构建失败", text)
        self.assertIn("boom", text)
        self.assertIn(str(report), text)

    def test_build_tool_missing_still_writes_report(self):
        # 构建工具在运行期缺失（command not found，退出码 127）同样必须留下
        # 报告，且写到配置路径。
        with temp_project() as root:
            cfg = load_config_text(root, CUSTOM_REPORT)
            missing = CommandResult(
                ["cmake"], 127, "", "[command not found] cmake", 0.0)
            with mock.patch("cxx_tools.audit.build.run_command",
                            return_value=missing):
                result = run_test_check(cfg, "asan")
            report = root / "logs" / "asan-run.txt"
            text = report.read_text(encoding="utf-8")
        self.assertTrue(result.build_error)
        self.assertEqual(result.report, report)
        self.assertIn("构建失败", text)
        self.assertIn("command not found", text)


class TestHelpers(unittest.TestCase):
    """环境变量、默认 cwd、可执行文件展开、报告渲染等纯逻辑。"""

    def test_test_env_defaults_and_overrides(self):
        with temp_project() as root:
            self.assertEqual(
                test_env(load_config_text(root, QTEST), "asan"),
                {"ASAN_OPTIONS": DEFAULT_ASAN_OPTIONS,
                 "QT_QPA_PLATFORM": "offscreen"})
            self.assertEqual(
                test_env(load_config_text(root, QTEST), "ubsan"),
                {"UBSAN_OPTIONS": DEFAULT_UBSAN_OPTIONS,
                 "QT_QPA_PLATFORM": "offscreen"})
            self.assertEqual(
                test_env(load_config_text(root, CTEST), "asan"),
                {"ASAN_OPTIONS": DEFAULT_ASAN_OPTIONS})
            self.assertEqual(
                test_env(load_config_text(root, QTEST_ENV), "asan"),
                {"ASAN_OPTIONS": "custom=1",
                 "QT_QPA_PLATFORM": "offscreen"})

    def test_default_cwd_depends_on_framework(self):
        with temp_project() as root:
            build = _build_result(root, build_dir=root / "build" / "asan")
            self.assertEqual(
                default_cwd(load_config_text(root, CTEST), build),
                root / "build" / "asan")
            self.assertEqual(
                default_cwd(load_config_text(root, QTEST), build),
                root)
            explicit = load_config_text(
                root, QTEST.replace('executables = ["tst_*"]',
                                    'executables = ["tst_*"]\ncwd = "src"'))
            self.assertEqual(default_cwd(explicit, build), root / "src")

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 假工具会额外生成 .bat")
    def test_expand_executables_prefers_build_dir_then_root(self):
        with temp_project() as root:
            build_dir = root / "build" / "asan"
            _fake_binary(build_dir, "tst_a", "exit 0\n")
            _fake_binary(root, "tst_root", "exit 0\n")
            found, problems = expand_executables(
                ["tst_*"], build_dir, root)
            self.assertEqual(problems, [])
            names = sorted(path.name for path in found)
            # 构建目录命中后不再回退项目根。
            self.assertEqual(names, ["tst_a"])

    def test_expand_executables_absolute_path(self):
        with temp_project() as root:
            binary = _fake_binary(root / "bin", "tst_abs", "exit 0\n")
            found, problems = expand_executables(
                [str(binary)], root / "build", root)
        self.assertEqual(problems, [])
        self.assertEqual(found, [binary])

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 假工具会额外生成 .bat")
    def test_expand_executables_ignores_object_files(self):
        with temp_project() as root:
            build_dir = root / "build" / "asan"
            _fake_binary(build_dir, "tst_a", "exit 0\n")
            # 构建目录里的中间产物不应被当成测试程序。
            write_text(build_dir / "tst_a.o", "object\n")
            found, problems = expand_executables(["tst_a*"], build_dir, root)
        self.assertEqual(problems, [])
        self.assertEqual([path.name for path in found], ["tst_a"])

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 假工具会额外生成 .bat")
    def test_expand_executables_only_objects_reports_problem(self):
        with temp_project() as root:
            build_dir = root / "build" / "asan"
            build_dir.mkdir(parents=True)
            write_text(build_dir / "tst_a.o", "object\n")
            found, problems = expand_executables(["tst_a*"], build_dir, root)
        self.assertEqual(found, [])
        self.assertEqual(len(problems), 1)
        self.assertIn("没有执行权限", problems[0])
        self.assertIn("tst_a.o", problems[0])

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 假工具会额外生成 .bat")
    def test_expand_executables_falls_back_to_root_past_intermediates(self):
        """构建目录只命中 .o 时不能挡住项目根里的真测试程序。"""
        with temp_project() as root:
            build_dir = root / "build" / "asan"
            build_dir.mkdir(parents=True)
            write_text(build_dir / "tst_a.o", "object\n")
            binary = _fake_binary(root, "tst_a", "exit 0\n")
            found, problems = expand_executables(["tst_a*"], build_dir, root)
        self.assertEqual(problems, [])
        self.assertEqual(found, [binary])

    def test_expand_executables_missing_reports_problem(self):
        with temp_project() as root:
            found, problems = expand_executables(
                ["tst_*"], root / "build" / "asan", root)
        self.assertEqual(found, [])
        self.assertEqual(len(problems), 1)
        self.assertIn("tst_*", problems[0])

    def test_render_report_contains_sections(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            build = _build_result(
                root, steps=[BuildStep(
                    "cmake 配置（asan 测试）", root,
                    CommandResult(["cmake", "-S", "."], 0, "out", "", 0.1))])
            runs = [
                TestRun("tst_a", CommandResult(
                    ["tst_a"], 1, "stdout", "stderr", 0.2), root),
            ]
            report = render_report(
                "asan", cfg, build, runs, False, ["测试程序不存在：x"])
        self.assertIn("# ASan 测试运行报告", report)
        self.assertIn("## 构建", report)
        self.assertIn("## 测试运行", report)
        self.assertIn("## 汇总", report)
        self.assertIn("命令: cmake -S .", report)
        self.assertIn("命令: tst_a", report)
        self.assertIn("退出码: 1", report)
        self.assertIn("[问题] 测试程序不存在：x", report)
        self.assertIn("结果: FAIL", report)

    def test_check_name_and_report_path(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            self.assertEqual(check_name("asan"), "asan-test")
            self.assertEqual(check_name("ubsan"), "ubsan-test")
            self.assertEqual(report_path(cfg, "asan"),
                             root / "reports" / "test-asan.txt")
            self.assertEqual(report_path(cfg, "ubsan"),
                             root / "reports" / "test-ubsan.txt")


class TestRegistryIntegration(unittest.TestCase):
    """注册表里新增的两项检查与预检元数据。"""

    def test_checks_are_registered(self):
        self.assertEqual(_spec("asan-test").name, "asan-test")
        self.assertEqual(_spec("ubsan-test").name, "ubsan-test")

    def test_no_test_config_has_no_required_tools(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            self.assertEqual(_spec("asan-test").tools(cfg), [])

    def test_windows_unsupported(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            with mock.patch("cxx_tools.common.host.is_windows",
                            return_value=True):
                self.assertIsNotNone(_spec("asan-test").unsupported(cfg))
                self.assertIsNotNone(_spec("ubsan-test").unsupported(cfg))
            with mock.patch("cxx_tools.common.host.is_windows",
                            return_value=False):
                self.assertIsNone(_spec("asan-test").unsupported(cfg))

    def test_describe_mentions_skip_when_not_configured(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            detail = _spec("asan-test").describe(cfg)
        self.assertIn("跳过", detail)
        self.assertIn("[test]", detail)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 上测试检查平台 SKIPPED")
    def test_describe_configured_shows_framework_and_report(self):
        with temp_project() as root:
            cfg = load_config_text(root, QTEST)
            detail = _spec("asan-test").describe(cfg)
        self.assertIn("framework=qtest", detail)
        self.assertIn("report=", detail)


if __name__ == "__main__":
    unittest.main()
