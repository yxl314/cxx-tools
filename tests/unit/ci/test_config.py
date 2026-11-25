# -*- coding: utf-8 -*-
"""ci/config 的单元测试。"""

from pathlib import Path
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

    def test_load_jobs_default_and_validation(self):
        self.assertEqual(4, self._load("")["jobs"])
        self.assertEqual(2, self._load("jobs = 2\n")["jobs"])
        for value in ("0", "-1", '"4"'):
            with self.assertRaises(ConfigError):
                self._load("jobs = {0}\n".format(value))

    def test_load_default_cmake_config(self):
        cfg = self._load("")
        self.assertEqual(cfg["build_system"], "cmake")
        self.assertEqual(cfg["build_config"]["mode"], "auto")
        self.assertEqual(cfg["output"]["build"], "all")

    def test_load_name_defaults_to_root_basename(self):
        cfg = self._load("")
        self.assertEqual(cfg["name"], self.root.name)

    def test_load_blank_name_falls_back_to_root_basename(self):
        for value in ('""', '"   "'):
            with self.subTest(value=value):
                cfg = self._load("name = {0}\n".format(value))
                self.assertEqual(cfg["name"], self.root.name)

    def test_load_keeps_explicit_name(self):
        cfg = self._load('name = "My App"\n')
        self.assertEqual(cfg["name"], "My App")

    def test_load_blank_optional_strings_use_defaults(self):
        cfg = self._load('root = ""\nsource_dir = "  "\n'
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

    def test_load_rejects_custom_build_with_configure_args(self):
        with self.assertRaises(ConfigError) as caught:
            self._load(
                'configure_args = ["-DCMAKE_BUILD_TYPE=Release"]\n'
                '[build]\nmode = "command"\ncommand = ["sh"]\n')
        self.assertIn("configure_args", str(caught.exception))

    def test_load_rejects_cmake_with_pro_project_file(self):
        (self.root / "app.pro").write_text("SOURCES += main.cpp\n",
                                           encoding="utf-8")
        with self.assertRaises(ConfigError) as caught:
            self._load('build_system = "cmake"\nproject_file = "app.pro"\n')
        self.assertIn("CMakeLists.txt", str(caught.exception))

    def test_load_rejects_qmake_with_cmake_project_file(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('build_system = "qmake"\n'
                       'project_file = "CMakeLists.txt"\n')
        self.assertIn(".pro", str(caught.exception))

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

    def test_load_rejects_removed_project_root_key(self):
        """旧字段 project_root 已删除，不再作为 root 的兼容别名。"""
        with self.assertRaises(ConfigError):
            self._load('project_root = "."\n')

    def test_load_rejects_missing_root(self):
        with self.assertRaises(ConfigError):
            self._load('root = "missing"\n')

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


if __name__ == "__main__":
    unittest.main()
