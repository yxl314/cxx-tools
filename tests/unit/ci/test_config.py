# -*- coding: utf-8 -*-
"""ci/config 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest


from cxx_tools.ci import config
from cxx_tools.common.errors import ConfigError


class TestConfig(unittest.TestCase):
    """load_config 的公开行为与失败分支。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.16)\nproject(test CXX)\n",
            encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _load(self, text):
        path = self.root / "ci.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def test_load_accepts_utf8_bom(self):
        path = self.root / "ci.toml"
        path.write_bytes(b"\xef\xbb\xbf[test]\nframework = \"ctest\"\n")
        cfg = config.load_config(str(path))
        self.assertEqual(cfg["test"]["framework"], "ctest")

    def test_load_default_cmake_config(self):
        cfg = self._load("")
        self.assertEqual(cfg["build_system"], "cmake")
        self.assertEqual(cfg["build_config"]["mode"], "auto")
        self.assertEqual(cfg["output"]["build"], "all")

    def test_load_name_defaults_to_project_root_basename(self):
        cfg = self._load("")
        self.assertEqual(cfg["name"], self.root.name)

    def test_load_blank_name_falls_back_to_project_root_basename(self):
        for value in ('""', '"   "'):
            with self.subTest(value=value):
                cfg = self._load("name = {0}\n".format(value))
                self.assertEqual(cfg["name"], self.root.name)

    def test_load_keeps_explicit_name(self):
        cfg = self._load('name = "My App"\n')
        self.assertEqual(cfg["name"], "My App")

    def test_load_blank_optional_strings_use_defaults(self):
        cfg = self._load('project_root = ""\nsource_dir = "  "\n'
                         'build_dir = ""\n[output]\ndir = ""\n')
        self.assertEqual(cfg["root"], str(self.root))
        self.assertEqual(cfg["build"], str(self.root / "build" / "ci"))
        self.assertEqual(cfg["output"]["dir"], str(self.root / "ci-logs"))

    def test_load_custom_command_build(self):
        cfg = self._load('[build]\nmode = "command"\ncommand = ["sh", "-c", "true"]\n')
        self.assertEqual(cfg["build_config"]["mode"], "command")

    def test_load_missing_file_raises(self):
        with self.assertRaises(ConfigError):
            config.load_config(str(self.root / "missing.toml"))

    def test_load_rejects_build_dir_outside_root(self):
        with self.assertRaises(ConfigError):
            self._load('build_dir = "../outside"\n')

    def test_load_rejects_build_dir_equal_to_source(self):
        with self.assertRaises(ConfigError):
            self._load('build_dir = "."\n')

    def test_load_rejects_custom_build_with_test_project(self):
        (self.root / "tests").mkdir()
        with self.assertRaises(ConfigError):
            self._load('[build]\nmode = "command"\ncommand = ["sh"]\n'
                       '[test]\nframework = "none"\n'
                       '[test_project]\nsource_dir = "tests"\n')

    def test_load_rejects_custom_build_with_project_file(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('project_file = "CMakeLists.txt"\n'
                       '[build]\nmode = "command"\ncommand = ["sh"]\n')
        message = str(caught.exception)
        self.assertIn("custom build mode", message)
        self.assertIn("project_file", message)

    def test_load_rejects_custom_build_with_build_system(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('build_system = "cmake"\n'
                       '[build]\nmode = "command"\ncommand = ["sh"]\n')
        message = str(caught.exception)
        self.assertIn("custom build mode", message)
        self.assertIn("build_system", message)

    def test_load_invalid_toml_raises(self):
        with self.assertRaises(ConfigError):
            self._load('key = [\n')

    def test_load_unreadable_file_raises(self):
        from unittest import mock
        path = self.root / "unreadable.toml"
        path.write_text("", encoding="utf-8")
        with mock.patch("cxx_tools.common.config.load_file",
                        side_effect=OSError("denied")):
            with self.assertRaises(ConfigError):
                config.load_config(str(path))

    def test_load_rejects_missing_project_root(self):
        with self.assertRaises(ConfigError):
            self._load('project_root = "missing"\n')

    def test_load_rejects_missing_source_dir(self):
        with self.assertRaises(ConfigError):
            self._load('source_dir = "missing"\n')

    def test_load_rejects_source_outside_root(self):
        import shutil
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        with self.assertRaises(ConfigError):
            self._load('source_dir = "{0}"\n'.format(outside))

    def test_load_rejects_unknown_build_system(self):
        with self.assertRaises(ConfigError):
            self._load('build_system = "meson"\n')

    def test_load_rejects_empty_project_file(self):
        with self.assertRaises(ConfigError):
            self._load('project_file = ""\n')

    def test_load_infers_qmake_from_project_file(self):
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        cfg = self._load('project_file = "app.pro"\n')
        self.assertEqual(cfg["build_system"], "qmake")

    def test_load_falls_back_to_config_name_when_root_has_no_basename(self):
        from unittest import mock
        with mock.patch("cxx_tools.ci.config.os.path.basename",
                        side_effect=["", "fallback-name"]):
            cfg = self._load("")
        self.assertEqual(cfg["name"], "fallback-name")

    def test_load_requires_real_framework_for_test_project(self):
        (self.root / "tests").mkdir()
        with self.assertRaises(ConfigError):
            self._load('[test]\nframework = "none"\n'
                       '[test_project]\nsource_dir = "tests"\n')

    def test_load_test_project_requires_real_test_framework(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._load('[test]\nframework = "none"\n'
                       '[test_project]\nsource_dir = "tests"\n')

    def test_load_test_project_with_real_framework(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        cfg = self._load('[test]\nframework = "ctest"\n'
                         '[test_project]\nsource_dir = "tests"\n')
        self.assertEqual(cfg["test_project"]["build_system"], "cmake")
        self.assertEqual(cfg["test_project"]["build"],
                         str(self.root / "build" / "ci-tests"))

    def test_load_accepts_explicit_build_system(self):
        cfg = self._load('build_system = "cmake"\n')
        self.assertEqual(cfg["build_system"], "cmake")

    def test_load_hooks_accepts_post_script(self):
        cfg = self._load(
            '[hooks]\npost = ["python3", "tools/post.py", "--ci"]\n'
            'timeout_sec = 30\n')
        self.assertEqual(cfg["hooks"]["post"],
                         ["python3", "tools/post.py", "--ci"])
        self.assertEqual(cfg["hooks"]["timeout_sec"], 30)

    def test_load_hooks_requires_post_and_valid_timeout(self):
        for text in (
                '[hooks]\n',
                '[hooks]\npost = "python3 tools/post.py"\n',
                '[hooks]\npost = []\n',
                '[hooks]\npost = ["python3", "tools/post.py"]\n'
                'timeout_sec = 0\n',
                '[hooks]\npost = ["python3", "tools/post.py"]\n'
                'unknown = true\n'):
            with self.assertRaises(ConfigError):
                self._load(text)


class TestCommonConfig(unittest.TestCase):
    """同目录 cxx_tools.toml 给缺失键提供默认值，显式配置优先。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.16)\nproject(test CXX)\n",
            encoding="utf-8")
        self.config_path = self.root / "ci.toml"
        self.common_path = self.root / "cxx_tools.toml"

    def tearDown(self):
        self._tmp.cleanup()

    def _load(self, text=""):
        self.config_path.write_text(text, encoding="utf-8")
        return config.load_config(str(self.config_path))

    def _write_common(self, text):
        self.common_path.write_text(text, encoding="utf-8")

    def test_common_values_fill_missing_keys(self):
        """build_dir/工具/configure_args/build_args 从公共配置继承。"""
        self._write_common(
            'build_dir = "build/shared"\n'
            'cmake = "cmake-custom"\n'
            'qmake = "qmake-custom"\n'
            'make = "make-custom"\n'
            'cmake_args = ["-DCMAKE_BUILD_TYPE=Release"]\n'
            'make_args = ["VERBOSE=1"]\n')
        cfg = self._load("")
        self.assertEqual(str(self.root / "build" / "shared"), cfg["build"])
        self.assertEqual("cmake-custom", cfg["tools"]["cmake"])
        self.assertEqual("qmake-custom", cfg["tools"]["qmake"])
        self.assertEqual("make-custom", cfg["tools"]["make"])
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Release"], cfg["configure_args"])
        self.assertEqual(["VERBOSE=1"], cfg["build_args"])

    def test_qmake_project_uses_common_qmake_args(self):
        """qmake 项目的 configure_args 取公共 qmake_args。"""
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        self._write_common(
            'cmake_args = ["-DCMAKE=1"]\n'
            'qmake_args = ["-after", "CONFIG-=precompile_header"]\n')
        cfg = self._load(
            'build_system = "qmake"\nproject_file = "app.pro"\n')
        self.assertEqual(["-after", "CONFIG-=precompile_header"],
                         cfg["configure_args"])

    def test_explicit_keys_win_over_common(self):
        """工具配置显式写出的键优先于公共配置。"""
        self._write_common(
            'build_dir = "build/shared"\ncmake = "common-cmake"\n'
            'cmake_args = ["-DCOMMON=1"]\nmake_args = ["COMMON=1"]\n')
        cfg = self._load(
            'build_dir = "build/mine"\n'
            'configure_args = ["-DMINE=1"]\n'
            'build_args = ["MINE=1"]\n'
            '[tools]\ncmake = "mine-cmake"\n')
        self.assertEqual(str(self.root / "build" / "mine"), cfg["build"])
        self.assertEqual("mine-cmake", cfg["tools"]["cmake"])
        self.assertEqual(["-DMINE=1"], cfg["configure_args"])
        self.assertEqual(["MINE=1"], cfg["build_args"])

    def test_explicit_empty_array_wins_over_common(self):
        """显式空数组表示真正的空列表，不回退公共配置。"""
        self._write_common('cmake_args = ["-DCOMMON=1"]\n')
        cfg = self._load("configure_args = []\n")
        self.assertEqual([], cfg["configure_args"])

    def test_common_absent_keeps_existing_defaults(self):
        """没有公共配置时结果与改动前一致（默认值不变）。"""
        cfg = self._load("")
        self.assertEqual(str(self.root / "build" / "ci"), cfg["build"])
        self.assertEqual([], cfg["configure_args"])
        self.assertEqual([], cfg["build_args"])
        self.assertEqual("cmake", cfg["tools"]["cmake"])
        self.assertEqual("ctest", cfg["tools"]["ctest"])

    def test_invalid_common_raises_with_path_and_key(self):
        """公共配置非法时报配置错误，信息含文件路径与键名。"""
        self._write_common("unknown_key = 1\n")
        with self.assertRaises(ConfigError) as caught:
            self._load("")
        message = str(caught.exception)
        self.assertIn("unknown_key", message)
        self.assertIn(str(self.common_path), message)


if __name__ == "__main__":
    unittest.main()
