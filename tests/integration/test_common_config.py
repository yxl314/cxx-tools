# -*- coding: utf-8 -*-
"""公共配置 ``cxx_tools.toml`` 的集成测试。

同一个项目目录里放公共配置 + 四个工具配置，各工具配置只保留独有键；
验证公共值分别进入四个工具的对应字段，且不会把工具特有的键串到一起。
"""

import os
import shutil
import tempfile
import unittest

from cxx_tools.audit.config.parse import load_config as load_audit
from cxx_tools.ci.config import load_config as load_ci
from cxx_tools.pkg import Config as PkgConfig
from cxx_tools.standardize.config import load_config as load_standardize
from cxx_tools.common.errors import ConfigError


class TestSharedCommonConfig(unittest.TestCase):
    """同一份 cxx_tools.toml 服务四个工具。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        with open(os.path.join(self.root, "CMakeLists.txt"), "w",
                  encoding="utf-8") as stream:
            stream.write("project(demo CXX)\n")
        os.makedirs(os.path.join(self.root, "src"))
        with open(os.path.join(self.root, "src", "main.cpp"), "w",
                  encoding="utf-8") as stream:
            stream.write("int main() { return 0; }\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, text):
        """在项目目录下写文件。"""
        with open(os.path.join(self.root, name), "w",
                  encoding="utf-8") as stream:
            stream.write(text)

    def _write_common(self, text):
        """写公共配置。"""
        self._write("cxx_tools.toml", text)

    def test_one_common_file_feeds_all_four_tools(self):
        """四个工具都读到公共值；工具配置里删掉的键由公共配置补齐。"""
        self._write_common(
            'build_dir = "build/shared"\n'
            'cmake = "cmake-custom"\n'
            'qmake = "qmake-custom"\n'
            'make = "make-custom"\n'
            'cmake_args = ["-DCMAKE_BUILD_TYPE=Release"]\n'
            'qmake_args = ["-after", "CONFIG-=precompile_header"]\n'
            'make_args = ["VERBOSE=1"]\n'
            'jobs = 6\n'
            'clang_tidy = "clang-tidy-18"\n')
        # 四个工具配置只写各自独有的键，公共键全部删掉。
        self._write("ci.toml", '[test]\nframework = "none"\n')
        self._write("standardize.toml",
                    '[standardize]\npaths = ["src"]\n')
        self._write("audit.toml", '[project]\nname = "demo"\nroot = "."\n')
        self._write("cxx_pkg.toml", '[project]\nname = "demo"\n')

        ci_cfg = load_ci(os.path.join(self.root, "ci.toml"))
        self.assertEqual(os.path.join(self.root, "build", "shared"),
                         ci_cfg["build"])
        self.assertEqual("cmake-custom", ci_cfg["tools"]["cmake"])
        self.assertEqual("qmake-custom", ci_cfg["tools"]["qmake"])
        self.assertEqual("make-custom", ci_cfg["tools"]["make"])
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Release"],
                         ci_cfg["configure_args"])
        self.assertEqual(["VERBOSE=1"], ci_cfg["build_args"])

        std_cfg = load_standardize(
            os.path.join(self.root, "standardize.toml"), self.root)
        self.assertEqual(os.path.join(self.root, "build", "shared"),
                         std_cfg["build_dir"])
        self.assertEqual(6, std_cfg["jobs"])
        self.assertEqual("cmake-custom", std_cfg["cmake"])
        self.assertEqual("qmake-custom", std_cfg["qmake"])
        self.assertEqual("make-custom", std_cfg["make"])
        self.assertEqual(["clang-tidy-18"],
                         std_cfg["clang_tidy_candidates"])
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Release"],
                         std_cfg["cmake_args"])
        self.assertEqual(["-after", "CONFIG-=precompile_header"],
                         std_cfg["qmake_args"])

        audit_cfg = load_audit(os.path.join(self.root, "audit.toml"))
        self.assertEqual(os.path.join(self.root, "build", "shared"),
                         str(audit_cfg.project.build_dir))
        self.assertEqual("qmake-custom", audit_cfg.project.qmake)
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Release"],
                         audit_cfg.project.configure_args)
        self.assertEqual("make-custom", audit_cfg.tools.make)
        self.assertEqual(["clang-tidy-18"], audit_cfg.tidy.clang_tidy)
        self.assertEqual(6, audit_cfg.tidy.jobs)

        pkg_cfg = PkgConfig(os.path.join(self.root, "cxx_pkg.toml"))
        self.assertEqual(
            os.path.join(self.root, "build", "shared"),
            pkg_cfg.path_value("build", "build_dir", "build"))
        self.assertEqual("cmake-custom", pkg_cfg.get("build", "cmake"))
        self.assertEqual("qmake-custom", pkg_cfg.get("build", "qmake"))
        self.assertEqual("make-custom", pkg_cfg.get("build", "make"))
        self.assertEqual("-DCMAKE_BUILD_TYPE=Release",
                         pkg_cfg.get("build", "cmake_args"))
        self.assertEqual("VERBOSE=1", pkg_cfg.get("build", "make_args"))

    def test_invalid_common_config_fails_all_four_loaders(self):
        """公共配置非法时四个工具都按配置错误失败。"""
        self._write_common("jobs = 0\n")
        self._write("ci.toml", "")
        self._write("standardize.toml", "[standardize]\n")
        self._write("audit.toml", '[project]\nname = "demo"\n')
        self._write("cxx_pkg.toml", '[project]\nname = "demo"\n')
        loaders = (
            ("ci", lambda: load_ci(os.path.join(self.root, "ci.toml"))),
            ("standardize", lambda: load_standardize(
                os.path.join(self.root, "standardize.toml"), self.root)),
            ("audit", lambda: load_audit(
                os.path.join(self.root, "audit.toml"))),
            ("pkg", lambda: PkgConfig(
                os.path.join(self.root, "cxx_pkg.toml"))),
        )
        for name, loader in loaders:
            with self.subTest(tool=name):
                with self.assertRaises(ConfigError) as caught:
                    loader()
                message = str(caught.exception)
                self.assertIn("jobs", message)
                self.assertIn("cxx_tools.toml", message)


if __name__ == "__main__":
    unittest.main()
