# -*- coding: utf-8 -*-
"""``cxx_tools.audit.config.validate`` 的单元测试。"""

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.config.validate import (check_build_dir, check_project_root,
                                       require_paths, require_project_file)
from cxx_tools.common.errors import ConfigError
from tests.support.audit.project import load_config_text, prepare_project

BASE = ('[project]\nname = "demo"\nroot = "."\nbuild_system = "cmake"\n'
        "[tidy]\nenabled = false\n[cpd]\nenabled = false\n"
        "[asan]\nenabled = false\n[valgrind]\nenabled = false\n")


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


if __name__ == "__main__":
    unittest.main()
