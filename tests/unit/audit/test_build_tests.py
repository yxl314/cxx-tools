# -*- coding: utf-8 -*-
"""``Builder.build_tests`` 的单元测试（构建命令全部用替身，不启动真实工具）。"""

import os
import unittest
from unittest import mock

from cxx_tools.audit.build import Builder
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.process import CommandResult
from tests.support.audit.fakes import fake_tool_env, write_fake_tool
from tests.support.audit.project import load_config_text, write_text
from tests.support.audit.project import temp_project

OK = CommandResult([], 0, "", "", 0.0)

MAIN = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"
build_dir = "build/audit"

[tidy]
[compat]
[cpd]
[debug]

[asan]
build_dir = "build/asan"

[ubsan]
build_dir = "build/ubsan"
checks = ["undefined", "integer"]

[test]
framework = "qtest"
executables = ["tst_*"]
"""

MAIN_CMAKE = MAIN

TEST_PROJECT_CMAKE = MAIN + """
[test_project]
source_dir = "tests"
build_system = "cmake"
build_dir = "build/tests"
configure_args = ["-DBUILD_TESTING=ON"]
"""

MAIN_QMAKE = """
[project]
name = "demo"
root = "."
build_system = "qmake"
project_file = "demo.pro"
target = "demo_app"
build_dir = "build/audit"

[tidy]
[compat]
[cpd]
[debug]
[asan]
[ubsan]

[test]
framework = "qtest"
executables = ["tst_*"]
"""

TEST_PROJECT_QMAKE = """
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
[ubsan]

[test]
framework = "qtest"
executables = ["tst_*"]

[test_project]
source_dir = "tests"
build_system = "qmake"
build_dir = "build/tests"
"""


def _prepare_qmake_tools(root):
    """准备记录 argv 的假 qmake/make，返回调用记录路径与假工具目录。"""
    bin_dir = root / "bin"
    bin_dir.mkdir()
    calls = root / "tool-calls.txt"
    write_fake_tool(
        bin_dir, "qmake",
        'echo "qmake $@" >> "{0}"\nexit 0\n'.format(calls))
    write_fake_tool(
        bin_dir, "make",
        'echo "make $@" >> "{0}"\nexit 0\n'.format(calls))
    return calls, bin_dir


class TestMainIntegratedBuild(unittest.TestCase):
    """测试集成主工程：复用 [asan]/[ubsan] 构建目录，构建全部目标。"""

    def test_asan_builds_all_targets_with_debug_and_sanitizer(self):
        with temp_project() as root:
            cfg = load_config_text(root, MAIN_CMAKE)
            calls = []

            def fake_run(command, **kwargs):
                calls.append((list(command), kwargs.get("cwd")))
                return CommandResult(command, 0, "", "", 0.0)

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                build = Builder(cfg).build_tests("asan")
        self.assertEqual(build.layout, "main")
        self.assertEqual(build.build_system, "cmake")
        self.assertEqual(build.build_dir, root / "build" / "asan")
        self.assertEqual(len(build.steps), 2)
        configure = calls[0][0]
        self.assertIn("-DCMAKE_BUILD_TYPE=Debug", configure)
        self.assertIn(
            "-DCMAKE_CXX_FLAGS=-fsanitize=address "
            "-fsanitize-address-use-after-return=always "
            "-fno-omit-frame-pointer -g", configure)
        self.assertIn("-DCMAKE_EXE_LINKER_FLAGS=-fsanitize=address",
                      configure)
        self.assertEqual(calls[1][0],
                         ["cmake", "--build", str(root / "build" / "asan"),
                          "-j", str(cfg.project.jobs)])
        self.assertNotIn("--target", calls[1][0])
        self.assertEqual(calls[1][1], root)

    def test_ubsan_adds_checks_to_compile_and_link_flags(self):
        with temp_project() as root:
            cfg = load_config_text(root, MAIN_CMAKE)
            calls = []

            def fake_run(command, **kwargs):
                calls.append(list(command))
                return CommandResult(command, 0, "", "", 0.0)

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                Builder(cfg).build_tests("ubsan")
        joined = " ".join(calls[0])
        self.assertIn("-fsanitize=undefined,integer", joined)
        self.assertIn("-DCMAKE_CXX_FLAGS=", joined)
        self.assertIn("-DCMAKE_EXE_LINKER_FLAGS=-fsanitize=undefined,integer",
                      calls[0])

    def test_unknown_kind_raises_build_error(self):
        with temp_project() as root:
            cfg = load_config_text(root, MAIN_CMAKE)
            with self.assertRaises(BuildError):
                Builder(cfg).build_tests("debug")


class TestStandaloneBuild(unittest.TestCase):
    """独立测试工程：用测试工程自己的入口与构建目录。"""

    def test_cmake_uses_test_project_entry_and_build_dir(self):
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, TEST_PROJECT_CMAKE)
            calls = []

            def fake_run(command, **kwargs):
                calls.append((list(command), kwargs.get("cwd")))
                return CommandResult(command, 0, "", "", 0.0)

            with mock.patch("cxx_tools.audit.build.run_command",
                            side_effect=fake_run):
                build = Builder(cfg).build_tests("asan")
        self.assertEqual(build.layout, "test_project")
        self.assertEqual(build.build_dir, root / "build" / "tests" / "asan")
        self.assertEqual(build.project_file, root / "tests" / "CMakeLists.txt")
        self.assertEqual(build.build_system, "cmake")
        configure = calls[0][0]
        self.assertIn("-S", configure)
        self.assertEqual(configure[configure.index("-S") + 1],
                         str(root / "tests"))
        self.assertIn("-DBUILD_TESTING=ON", configure)
        self.assertEqual(calls[0][1], root / "tests")
        self.assertIn("--build", calls[1][0])
        # 独立测试工程的构建命令也在测试工程根目录执行，报告里的 cwd 不撒谎。
        self.assertEqual(calls[1][1], root / "tests")
        self.assertEqual(build.steps[1].cwd, root / "tests")

    def test_default_test_project_build_dir_is_base_plus_variant(self):
        body = TEST_PROJECT_CMAKE.replace(
            'build_dir = "build/tests"\n', "")
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.audit.build.run_command",
                            return_value=OK):
                build = Builder(cfg).build_tests("ubsan")
        self.assertEqual(build.build_dir,
                         root / "build" / "audit-tests" / "ubsan")

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假 qmake/make 用 POSIX sh 脚本实现")
    def test_qmake_uses_test_project_file_debug_and_sanitizer(self):
        with temp_project() as root:
            write_text(root / "tests" / "tests.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, TEST_PROJECT_QMAKE)
            calls, bin_dir = _prepare_qmake_tools(root)
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear):
                build = Builder(cfg).build_tests("asan")
            recorded = calls.read_text(encoding="utf-8")
        self.assertEqual(build.layout, "test_project")
        self.assertEqual(build.build_system, "qmake")
        self.assertEqual(build.build_dir, root / "build" / "tests" / "asan")
        self.assertIn("qmake", recorded)
        self.assertIn(str(root / "tests" / "tests.pro"), recorded)
        self.assertIn("QMAKE_CXXFLAGS+=-fsanitize=address", recorded)
        self.assertIn("QMAKE_LFLAGS+=-fsanitize=address", recorded)
        self.assertIn("QMAKE_LINK=clang++", recorded)
        self.assertIn("CONFIG+=debug", recorded)
        self.assertIn("make -j{0}".format(cfg.project.jobs), recorded)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假 qmake/make 用 POSIX sh 脚本实现")
    def test_main_qmake_test_build_does_not_override_target(self):
        with temp_project() as root:
            write_text(root / "demo.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, MAIN_QMAKE)
            calls, bin_dir = _prepare_qmake_tools(root)
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear):
                Builder(cfg).build_tests("ubsan")
            recorded = calls.read_text(encoding="utf-8")
        self.assertIn("qmake", recorded)
        self.assertNotIn("TARGET=demo_app", recorded)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: 假 qmake/make 用 POSIX sh 脚本实现")
    def test_qmake_explicit_project_file_is_root_relative(self):
        body = TEST_PROJECT_QMAKE.replace(
            'build_dir = "build/tests"',
            'project_file = "tests/custom.pro"\nbuild_dir = "build/tests"')
        with temp_project() as root:
            write_text(root / "tests" / "custom.pro", "TEMPLATE = app\n")
            cfg = load_config_text(root, body)
            calls, bin_dir = _prepare_qmake_tools(root)
            env, clear = fake_tool_env(bin_dir)
            with mock.patch.dict(os.environ, env, clear=clear):
                build = Builder(cfg).build_tests("asan")
            recorded = calls.read_text(encoding="utf-8")
        self.assertEqual(build.project_file, root / "tests" / "custom.pro")
        self.assertIn(str(root / "tests" / "custom.pro"), recorded)

    def test_build_dir_outside_project_raises(self):
        body = TEST_PROJECT_CMAKE.replace(
            'build_dir = "build/tests"', 'build_dir = "../outside"')
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, body)
            with self.assertRaises(BuildError) as raised:
                Builder(cfg).build_tests("asan")
        self.assertIn("outside project root", str(raised.exception))

    def test_configure_failure_reports_command_and_cwd(self):
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt",
                       "project(tests CXX)\n")
            cfg = load_config_text(root, TEST_PROJECT_CMAKE)
            failed = CommandResult(
                ["cmake", "-S", "tests", "-B", "build"],
                1, "", "configure boom", 0.0)
            with mock.patch("cxx_tools.audit.build.run_command",
                            return_value=failed):
                with self.assertRaises(BuildError) as raised:
                    Builder(cfg).build_tests("asan")
        message = str(raised.exception)
        self.assertIn("失败（退出码 1）", message)
        self.assertIn("命令: cmake -S tests -B build", message)
        self.assertIn("目录: {0}".format(root / "tests"), message)
        self.assertIn("configure boom", message)


if __name__ == "__main__":
    unittest.main()
