# -*- coding: utf-8 -*-
"""发行包元数据的一致性测试：单发行包 cxx-tools、五个入口、版本单一来源。"""

import importlib
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools import __version__
from cxx_tools.common.toml import load_file

EXPECTED_SCRIPTS = {
    "cxx-audit": "cxx_tools.audit.cli:main",
    "cxx-ci": "cxx_tools.ci:main",
    "cxx-standardize": "cxx_tools.standardize:main",
    "cxx-pkg": "cxx_tools.pkg.cli:main",
    "cxx-tools": "cxx_tools.__main__:main",
}
EXPECTED_PACKAGES = ("common", "ci", "standardize", "audit", "pkg")


def _pyproject():
    """读取仓库 pyproject.toml。"""
    return load_file(str(Path(PROJECT_ROOT) / "pyproject.toml"))


class TestPackaging(unittest.TestCase):
    """发行包命名、入口与版本的一致性。"""

    def test_project_name_and_version(self):
        """单发行包名为 cxx-tools，版本来自 cxx_tools.__version__。"""
        project = _pyproject()["project"]
        self.assertEqual("cxx-tools", project["name"])
        self.assertEqual(["version"], project["dynamic"])
        self.assertEqual("1.0.0", __version__)

    def test_console_scripts_are_importable(self):
        """五个入口都指向可调用的真实函数。"""
        scripts = _pyproject()["project"]["scripts"]
        self.assertEqual(EXPECTED_SCRIPTS, scripts)
        for name, target in scripts.items():
            with self.subTest(script=name):
                module_name, attribute = target.split(":")
                module = importlib.import_module(module_name)
                self.assertTrue(callable(getattr(module, attribute, None)))

    def test_five_packages_are_installable(self):
        """包发现规则覆盖 common 与四个工具包。"""
        pyproject = _pyproject()["tool"]["setuptools"]["packages"]["find"]
        self.assertEqual(["src"], pyproject["where"])
        for package in EXPECTED_PACKAGES:
            with self.subTest(package=package):
                init = Path(PROJECT_ROOT) / "src" / "cxx_tools" / package / "__init__.py"
                self.assertTrue(init.is_file())

    def test_readme_and_license_exist(self):
        """pyproject 引用的 README 与许可证文件存在。"""
        project = _pyproject()["project"]
        self.assertTrue((Path(PROJECT_ROOT) / project["readme"]).is_file())
        self.assertTrue((Path(PROJECT_ROOT) / "LICENSE").is_file())

    def test_dispatcher_covers_four_tools(self):
        """cxx-tools 分发器的子命令覆盖四个工具。"""
        from cxx_tools import __main__ as dispatcher
        self.assertEqual({"audit", "ci", "standardize", "pkg"},
                         set(dispatcher.COMMANDS))


if __name__ == "__main__":
    unittest.main()
