# -*- coding: utf-8 -*-
"""``examples/`` 配置样例的回归测试。

样例必须保持合法 TOML、包含该工具的主表，并能被当前配置加载器读取；
模板类样例（``*.toml.example``）按模板语义放宽路径检查，避免把占位路径
误判成坏样例。
"""

import glob
import os
import tomllib
import unittest

from tests.support.bootstrap import REPO_ROOT

from cxx_tools.audit.config.parse import load_config as load_audit
from cxx_tools.ci import constants as ci_constants
from cxx_tools.ci.config import load_config as load_ci
from cxx_tools.pkg import Config as PkgConfig
from cxx_tools.standardize.config import load_config as load_standardize


def _examples(relative_pattern):
    """返回仓库内匹配的样例文件（按路径排序，便于稳定报错）。"""
    return sorted(glob.glob(os.path.join(REPO_ROOT, relative_pattern),
                            recursive=True))


def _load_toml(path):
    """用标准库 tomllib 读取 TOML 文件。"""
    with open(path, "rb") as handle:
        return tomllib.load(handle)


class TestExamples(unittest.TestCase):
    """examples 目录下的样例配置。"""

    def test_examples_exist(self):
        """四类样例都在（缺失说明搬运时漏了文件）。"""
        for pattern in ("examples/audit/*.toml", "examples/ci/**/*.toml*",
                        "examples/standardize/*.toml*", "examples/pkg/*.toml"):
            with self.subTest(pattern=pattern):
                self.assertTrue(_examples(pattern), pattern)

    def test_every_example_parses(self):
        """每个样例都是合法 TOML，且顶层是非空表。"""
        paths = _examples("examples/**/*.toml*")
        self.assertGreaterEqual(len(paths), 20)
        for path in paths:
            with self.subTest(path=os.path.relpath(path, REPO_ROOT)):
                data = _load_toml(path)
                self.assertIsInstance(data, dict)
                self.assertTrue(data)

    def test_audit_examples_load_with_current_config(self):
        """audit 样例能被当前配置模型加载。"""
        paths = _examples("examples/audit/*.toml")
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=os.path.relpath(path, REPO_ROOT)):
                cfg = load_audit(path)
                self.assertTrue(cfg.project.name)

    def test_ci_project_examples_load(self):
        """ci 工程示例能被当前配置模型加载。"""
        paths = _examples("examples/ci/projects/**/ci.toml")
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=os.path.relpath(path, REPO_ROOT)):
                cfg = load_ci(path)
                self.assertIn(cfg["build_system"], ("cmake", "qmake", "custom"))

    def test_ci_template_has_known_keys(self):
        """ci 模板的顶层键都在已知集合内（防止示例与配置模型漂移）。"""
        for path in _examples("examples/ci/*.toml*"):
            with self.subTest(path=os.path.relpath(path, REPO_ROOT)):
                unknown = set(_load_toml(path)) - ci_constants.TOP_KEYS
                self.assertEqual(set(), unknown)

    def test_standardize_templates_load(self):
        """standardize 模板能被当前配置模型读取（占位路径不校验存在性）。"""
        paths = _examples("examples/standardize/*.toml*")
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=os.path.relpath(path, REPO_ROOT)):
                cfg = load_standardize(path, require_paths=False)
                self.assertIn("standardize", _load_toml(path))
                self.assertTrue(cfg["format"])

    def test_pkg_examples_load(self):
        """pkg 样例能被当前配置模型加载。"""
        paths = _examples("examples/pkg/*.toml")
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=os.path.relpath(path, REPO_ROOT)):
                PkgConfig(path)


if __name__ == "__main__":
    unittest.main()
