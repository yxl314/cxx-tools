# -*- coding: utf-8 -*-
"""``cxx_tools.audit.config.validate`` 的单元测试。"""

import os
import tempfile
import unittest
from pathlib import Path


from cxx_tools.audit.config.validate import (check_artifact_file,
                                       check_build_dir, check_project_root,
                                       check_report_dir, check_report_file,
                                       check_write_file,
                                       looks_like_prior_artifact,
                                       looks_like_prior_report,
                                       require_paths, require_project_file,
                                       require_test_cwd,
                                       require_test_project,
                                       require_test_report)
from cxx_tools.common.errors import ConfigError
from tests.support.audit.project import (load_config_text, prepare_project,
                                         temp_project, write_text)

BASE = ('[project]\nname = "demo"\nroot = "."\nbuild_system = "cmake"\n'
        "[tidy]\n[cpd]\n"
        "[asan]\n[debug]\n")


class TestValidate(unittest.TestCase):
    """路径可用性与构建目录护栏。"""

    def test_check_project_root_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(
                Path(tmp), '[project]\nname = "demo"\nroot = "missing"\n')
            with self.assertRaises(ConfigError):
                check_project_root(cfg)

    def test_check_project_root_existing_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            check_project_root(load_config_text(Path(tmp), BASE))

    def test_require_paths_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                require_paths(Path(tmp), ["missing"], "source")

    def test_require_paths_existing_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_project(Path(tmp))
            require_paths(root, ["src"], "source")

    def test_require_project_file_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config_text(Path(tmp), BASE)
            with self.assertRaises(ConfigError):
                require_project_file(cfg)

    def test_require_project_file_existing_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepare_project(Path(tmp))
            require_project_file(load_config_text(Path(tmp), BASE))

    def test_check_build_dir_inside_root_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            check_build_dir(root, root / "build" / "asan", "asan.build_dir")

    def test_check_build_dir_equals_root_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ConfigError):
                check_build_dir(root, root, "asan.build_dir")

    def test_check_build_dir_outside_root_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ConfigError):
                check_build_dir(root, root / ".." / "outside", "asan.build_dir")


class TestReportPaths(unittest.TestCase):
    """运行期报告路径：不能是目录，父路径必须可创建。"""

    QTEST = BASE + ('[test]\nframework = "qtest"\n'
                    'executables = ["tst_a"]\n')

    def test_existing_directory_report_path_raises(self):
        with temp_project() as root:
            (root / "reports").mkdir()
            cfg = load_config_text(
                root, self.QTEST + 'report_asan = "reports"\n')
            with self.assertRaises(ConfigError):
                require_test_report(cfg, "asan")

    def test_report_path_under_existing_file_parent_raises(self):
        with temp_project() as root:
            write_text(root / "blocked", "not a directory\n")
            cfg = load_config_text(
                root, self.QTEST + 'report_asan = "blocked/asan.txt"\n')
            with self.assertRaises(ConfigError):
                require_test_report(cfg, "asan")

    def test_report_path_with_creatable_parent_passes(self):
        with temp_project() as root:
            cfg = load_config_text(
                root, self.QTEST + 'report_asan = "logs/deep/asan.txt"\n')
            require_test_report(cfg, "asan")
            # 预检只校验，不创建目录。
            self.assertFalse((root / "logs").exists())

    def test_per_variant_report_validation(self):
        # asan-test 只校验 report_asan：配错的 report_ubsan 不拦路。
        with temp_project() as root:
            (root / "bad").mkdir()
            cfg = load_config_text(
                root, self.QTEST + 'report_ubsan = "bad"\n')
            require_test_report(cfg, "asan")
            with self.assertRaises(ConfigError):
                require_test_report(cfg, "ubsan")

    def test_check_report_file_accepts_missing_nested_path(self):
        with temp_project() as root:
            check_report_file(root / "a" / "b" / "report.txt", "report")


class TestWriteTargets(unittest.TestCase):
    """工具主动写盘的报告/产物路径：项目根内 + 不覆盖源码（bug-hunt NA-1）。"""

    def test_write_file_under_root_passes(self):
        with temp_project() as root:
            check_write_file(root, root / "reports" / "compat.txt",
                             "compat.report")

    def test_write_file_parent_escape_raises(self):
        with temp_project() as root:
            with self.assertRaises(ConfigError) as raised:
                check_write_file(root, root / ".." / "escape.txt",
                                 "compat.report")
        self.assertIn("outside project root", str(raised.exception))

    def test_write_file_absolute_outside_raises(self):
        with temp_project() as root:
            with self.assertRaises(ConfigError):
                check_write_file(root, Path(tempfile.gettempdir())
                                 / "audit-escape.txt", "tidy.report")

    def test_write_file_that_would_overwrite_source_raises(self):
        # report 指向已有源码时必须报配置错误：运行期会把它覆盖成报告。
        with temp_project() as root:
            source = write_text(root / "src" / "util.cpp", "int main(){}\n")
            with self.assertRaises(ConfigError) as raised:
                check_write_file(root, source, "compat.report")
        self.assertIn("must not overwrite", str(raised.exception))

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_write_file_symlink_to_source_raises(self):
        # 报告路径本身是项目内符号链接、实际指向源码：realpath 后仍是源码，
        # 写下去会覆盖源码。
        with temp_project() as root:
            link = root / "reports" / "compat.txt"
            link.parent.mkdir()
            link.symlink_to(root / "src" / "util.cpp")
            source = write_text(root / "src" / "util.cpp", "int main(){}\n")
            with self.assertRaises(ConfigError):
                check_write_file(root, link, "compat.report")
            self.assertEqual(source.read_text(encoding="utf-8"), "int main(){}\n")

    def test_write_file_overwriting_previous_report_passes(self):
        # 正常重跑：上一次的报告（内容可识别）允许覆盖。
        with temp_project() as root:
            report = write_text(root / "reports" / "compat.txt",
                                "# 兼容性检查\n# 文件: 1\n")
            check_write_file(root, report, "compat.report")

    def test_write_file_overwriting_previous_json_summary_passes(self):
        # summary 形态的旧产物（含 checks 列表）同样可识别。
        with temp_project() as root:
            report = write_text(
                root / "reports" / "old.json",
                '{"ok": true, "checks": []}\n')
            check_write_file(root, report, "compat.report")

    def test_write_file_overwriting_empty_report_passes(self):
        # 上一次写到一半留下的空报告：覆盖没有数据损失。
        with temp_project() as root:
            report = write_text(root / "reports" / "compat.txt", "")
            check_write_file(root, report, "compat.report")

    def test_write_file_unrecognized_txt_at_root_is_rejected(self):
        # NA-1 残留缺口：任意已有 .txt（内容不是本工具报告）不能被覆盖。
        with temp_project() as root:
            target = write_text(root / "notes.txt", "hand written notes\n")
            with self.assertRaises(ConfigError) as raised:
                check_write_file(root, target, "compat.report")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_write_file_cmakelists_is_rejected(self):
        # NA-1 实测绕过：CMakeLists.txt 后缀是 .txt，旧后缀白名单放行。
        with temp_project() as root:
            cmake = write_text(root / "CMakeLists.txt",
                               "cmake_minimum_required(VERSION 3.16)\n"
                               "project(demo CXX)\n")
            with self.assertRaises(ConfigError) as raised:
                check_write_file(root, cmake, "compat.report")
            self.assertEqual(
                cmake.read_text(encoding="utf-8"),
                "cmake_minimum_required(VERSION 3.16)\nproject(demo CXX)\n")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_write_file_gitignore_is_rejected(self):
        with temp_project() as root:
            ignore = write_text(root / ".gitignore", "build/\nreports/\n")
            with self.assertRaises(ConfigError) as raised:
                check_write_file(root, ignore, "tidy.report")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_write_file_readme_is_rejected(self):
        with temp_project() as root:
            readme = write_text(root / "README.md", "# Demo\n")
            with self.assertRaises(ConfigError) as raised:
                check_write_file(root, readme, "cpd.report")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_write_file_makefile_is_rejected(self):
        with temp_project() as root:
            makefile = write_text(root / "Makefile", "all:\n\ttrue\n")
            with self.assertRaises(ConfigError) as raised:
                check_write_file(root, makefile, "compat.report")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_write_file_inside_dedicated_reports_dir_passes(self):
        # 专用报告目录是本工具的输出目录：其中的旧文件允许重写。
        with temp_project() as root:
            report = write_text(root / "reports" / "compat.txt",
                                "任意内容（用户可能手工改过）\n")
            check_write_file(root, report, "compat.report",
                             root / "reports")

    def test_write_file_reports_dir_equal_root_does_not_reopen_bypass(self):
        # [reports].dir = "." 时不能用"位于报告目录内"放行覆盖项目文件。
        with temp_project() as root:
            cmake = write_text(root / "CMakeLists.txt",
                               "project(demo CXX)\n")
            with self.assertRaises(ConfigError):
                check_write_file(root, cmake, "compat.report", root)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_write_file_symlink_to_prior_report_outside_reports_dir(self):
        # 报告路径是符号链接、目标可识别为本工具旧报告：允许覆盖链接目标。
        with temp_project() as root:
            target = write_text(root / "reports" / "old.txt",
                                "# 兼容性检查\n")
            link = root / "current.txt"
            link.symlink_to(target)
            check_write_file(root, link, "compat.report")

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_write_file_through_symlink_dir_escape_raises(self):
        with temp_project() as root:
            outside = root.parent / "audit-outside-reports"
            outside.mkdir(exist_ok=True)
            try:
                (root / "reports").symlink_to(outside, target_is_directory=True)
                with self.assertRaises(ConfigError) as raised:
                    check_write_file(root, root / "reports" / "compat.txt",
                                     "compat.report")
                self.assertIn("outside project root", str(raised.exception))
            finally:
                outside.rmdir()

    def test_report_dir_outside_root_raises(self):
        with temp_project() as root:
            with self.assertRaises(ConfigError):
                check_report_dir(root, root / ".." / "logs", "reports.dir")

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_report_dir_symlink_escape_raises(self):
        with temp_project() as root:
            outside = root.parent / "audit-outside-logs"
            outside.mkdir(exist_ok=True)
            try:
                (root / "logs").symlink_to(outside, target_is_directory=True)
                with self.assertRaises(ConfigError):
                    check_report_dir(root, root / "logs", "reports.dir")
            finally:
                outside.rmdir()

    def test_report_dir_inside_root_missing_passes(self):
        with temp_project() as root:
            check_report_dir(root, root / "build" / "reports", "reports.dir")


class TestArtifactWriteTargets(unittest.TestCase):
    """构建产物 output：只允许覆盖上一次的产物，不覆盖普通文件。"""

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 无 POSIX 执行位语义，"
                     "产物只按二进制后缀识别")
    def test_existing_executable_output_passes(self):
        with temp_project() as root:
            artifact = root / "artifacts" / "asan-demo"
            write_text(artifact, "fake-binary\n")
            artifact.chmod(0o755)
            check_artifact_file(root, artifact, "asan.output")

    def test_binary_suffix_output_passes(self):
        with temp_project() as root:
            artifact = root / "artifacts" / "asan-demo.exe"
            write_text(artifact, "fake-binary\n")
            check_artifact_file(root, artifact, "asan.output")

    def test_existing_non_executable_output_is_rejected(self):
        with temp_project() as root:
            target = root / "artifacts" / "notes"
            write_text(target, "not an artifact\n")
            with self.assertRaises(ConfigError) as raised:
                check_artifact_file(root, target, "asan.output")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_makefile_output_is_rejected(self):
        with temp_project() as root:
            makefile = root / "Makefile"
            write_text(makefile, "all:\n\ttrue\n")
            with self.assertRaises(ConfigError) as raised:
                check_artifact_file(root, makefile, "debug.output")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_source_output_is_rejected(self):
        with temp_project() as root:
            source = write_text(root / "src" / "a.cpp", "int main(){}\n")
            source.chmod(0o755)
            with self.assertRaises(ConfigError):
                check_artifact_file(root, source, "debug.output")


class TestReportRecognition(unittest.TestCase):
    """旧报告识别函数：只看可识别的旧产物，不放行 CMakeLists.txt。"""

    def test_recognizes_each_report_banner(self):
        with temp_project() as root:
            for index, header in enumerate((
                    "# 兼容性检查\n", "# clang-tidy\n", "# CPD\n",
                    "# ASan 测试运行报告\n", "# UBSan 测试运行报告\n",
                    "cxx-audit summary\n================\n")):
                path = write_text(root / ("r{0}.txt".format(index)), header)
                self.assertTrue(looks_like_prior_report(path), header)

    def test_does_not_recognize_cmakelists_or_arbitrary_text(self):
        with temp_project() as root:
            cmake = write_text(root / "CMakeLists.txt",
                               "cmake_minimum_required(VERSION 3.16)\n")
            notes = write_text(root / "notes.txt", "some notes\n")
            self.assertFalse(looks_like_prior_report(cmake))
            self.assertFalse(looks_like_prior_report(notes))

    def test_artifact_recognition(self):
        with temp_project() as root:
            executable = root / "demo"
            write_text(executable, "bin\n")
            self.assertFalse(looks_like_prior_artifact(executable))
            executable.chmod(0o755)
            if os.name != "nt":
                self.assertTrue(looks_like_prior_artifact(executable))


class TestWithinRoot(unittest.TestCase):
    """配置路径的项目根内校验。"""

    def test_explicit_test_cwd_outside_root_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = prepare_project(base / "project")
            (base / "shared").mkdir()
            cfg = load_config_text(
                root, BASE + ('[test]\nframework = "qtest"\n'
                              'executables = ["tst_a"]\ncwd = "../shared"\n'))
            with self.assertRaises(ConfigError):
                require_test_cwd(cfg)

    def test_test_project_file_outside_root_raises(self):
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt", "project(t CXX)\n")
            cfg = load_config_text(root, BASE + (
                '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
                '[test_project]\nsource_dir = "tests"\n'
                'project_file = "../outside/CMakeLists.txt"\n'))
            with self.assertRaises(ConfigError) as raised:
                require_test_project(cfg)
        self.assertIn("outside project root", str(raised.exception))

    def test_test_project_file_relative_to_project_root_is_accepted(self):
        with temp_project() as root:
            write_text(root / "tests" / "CMakeLists.txt", "project(t CXX)\n")
            cfg = load_config_text(root, BASE + (
                '[test]\nframework = "qtest"\nexecutables = ["tst_a"]\n'
                '[test_project]\nsource_dir = "tests"\n'
                'project_file = "tests/CMakeLists.txt"\n'))
            require_test_project(cfg)


if __name__ == "__main__":
    unittest.main()
