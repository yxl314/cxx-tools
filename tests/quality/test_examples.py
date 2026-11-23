# -*- coding: utf-8 -*-
"""``examples/`` 配置样例的回归测试：所有样例都必须能被内置 TOML 解析器读回。"""

import glob
import os
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common.toml import load_file


def _examples(pattern):
    """返回匹配的样例文件（依赖仓库根定位，避免绝对路径）。"""
    return sorted(glob.glob(os.path.join(PROJECT_ROOT, pattern), recursive=True))


class TestExamples(unittest.TestCase):
    """examples 目录下的样例配置。"""

    def test_examples_exist(self):
        """四类样例都在（缺失说明搬运时漏了文件）。"""
        for pattern in ("examples/audit/*.toml", "examples/ci/**/*.toml*",
                        "examples/standardize/*.toml*", "examples/pkg/*.toml"):
            with self.subTest(pattern=pattern):
                self.assertTrue(_examples(pattern), pattern)

    def test_every_example_parses(self):
        """每个样例都是合法 TOML，且顶层是表。"""
        paths = _examples("examples/**/*.toml*")
        self.assertGreaterEqual(len(paths), 20)
        for path in paths:
            with self.subTest(path=os.path.relpath(path, PROJECT_ROOT)):
                data = load_file(path)
                self.assertIsInstance(data, dict)
                self.assertTrue(data)

    def test_audit_examples_have_project_table(self):
        """audit 样例至少包含 [project].name；build_system 出现时必须合法。"""
        for path in _examples("examples/audit/*.toml"):
            with self.subTest(path=os.path.relpath(path, PROJECT_ROOT)):
                project = load_file(path).get("project", {})
                self.assertIn("name", project)
                if "build_system" in project:
                    self.assertIn(project["build_system"], ("cmake", "qmake"))

    def test_ci_examples_have_known_top_level_keys(self):
        """ci 样例的顶层键都在已知集合内（防止示例与配置模型漂移）。"""
        known = {"name", "build_system", "source_dir", "build_dir",
                 "project_file", "configure_args", "build", "test",
                 "test_project", "tools", "clean", "hooks", "output"}
        for path in _examples("examples/ci/**/*.toml*"):
            with self.subTest(path=os.path.relpath(path, PROJECT_ROOT)):
                data = load_file(path)
                unknown = set(data) - known
                self.assertEqual(set(), unknown)

    def test_standardize_examples_have_standardize_table(self):
        """standardize 样例以 [standardize] 为主表。"""
        for path in _examples("examples/standardize/*.toml*"):
            with self.subTest(path=os.path.relpath(path, PROJECT_ROOT)):
                self.assertIn("standardize", load_file(path))

    def test_pkg_examples_have_project_and_package(self):
        """pkg 样例至少包含 [project] 与 [package]。"""
        for path in _examples("examples/pkg/*.toml"):
            with self.subTest(path=os.path.relpath(path, PROJECT_ROOT)):
                data = load_file(path)
                self.assertIn("project", data)
                self.assertIn("package", data)


if __name__ == "__main__":
    unittest.main()
