# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.context`` 的单元测试：打包上下文的默认值规则。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.pkg.formats.context import PackageContext


class TestContext(unittest.TestCase):
    """PackageContext 的空值语义与可变字段隔离。"""

    def _context(self, **kwargs):
        """构造一个基础上下文。"""
        return PackageContext(
            name="ctx", version="1.0.0", stage_root="/stage",
            work_dir="/work", out_dir="/dist", install_dir="/opt/ctx",
            arch=("x86_64", "amd64", "x86_64"), **kwargs)

    def test_description_falls_back_to_project_name(self):
        """空描述按项目名处理。"""
        self.assertEqual("ctx", self._context(description="").description)

    def test_maintainer_falls_back_to_unknown(self):
        """空维护者按 unknown 处理。"""
        self.assertEqual("unknown", self._context(maintainer="").maintainer)

    def test_license_defaults_to_proprietary(self):
        """未提供许可证时按 Proprietary 处理（保持既有 rpm 行为）。"""
        self.assertEqual("Proprietary", self._context().license)

    def test_license_falls_back_when_empty(self):
        """空许可证按未设置处理，回退 Proprietary。"""
        self.assertEqual("Proprietary", self._context(license="").license)

    def test_extra_paths_default_is_empty_list(self):
        """未给额外路径时是空列表。"""
        self.assertEqual([], self._context().extra_paths)

    def test_extra_paths_are_copied(self):
        """额外路径列表被复制，调用方后续修改不串入上下文。"""
        source = ["/etc/app.conf"]
        context = self._context(extra_paths=source)
        source.append("/usr/bin/helper")
        self.assertEqual(["/etc/app.conf"], context.extra_paths)


if __name__ == "__main__":
    unittest.main()
