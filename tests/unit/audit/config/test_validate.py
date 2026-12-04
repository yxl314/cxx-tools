# -*- coding: utf-8 -*-
"""``cxx_tools.audit.config.validate`` 的单元测试。"""

import tempfile
import unittest
from pathlib import Path


from cxx_tools.audit.config.validate import (check_build_dir, check_project_root,
                                       check_report_file, require_paths,
                                       require_project_file, require_test_cwd,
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
