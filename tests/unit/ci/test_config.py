# -*- coding: utf-8 -*-
"""ci/config 的单元测试。"""

import os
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
        cfg = self._load('source_dir = "  "\n'
                         'build_dir = ""\n[output]\ndir = ""\n'
                         '[project]\nroot = ""\n')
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
        with mock.patch("builtins.open",
                        side_effect=OSError("denied")):
            with self.assertRaises(ConfigError):
                config.load_config(str(path))

    def test_load_rejects_missing_root(self):
        with self.assertRaises(ConfigError):
            self._load('[project]\nroot = "missing"\n')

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

        def fake_basename(value):
            # 只把项目根本身当成"没有 basename"（模拟根目录），其它路径照常；
            # 大小写探测等其它调用方对 basename 的调用不应消耗 mock 序列。
            if os.path.normpath(value) == os.path.normpath(str(self.root)):
                return ""
            return "fallback-name"

        with mock.patch("cxx_tools.ci.config.os.path.basename",
                        side_effect=fake_basename):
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
        self.assertEqual(cfg["test_project"]["build_dir"],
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


class TestRound3Config(unittest.TestCase):
    """第三轮：多配置构建入口、[env] 校验、路径边界与 UNC 根。"""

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

    # --- CI3-2：多配置生成器的构建配置入口 ---

    def test_build_config_defaults_to_debug(self):
        cfg = self._load("")
        self.assertEqual("Debug", cfg["build_config"]["config"])
        self.assertFalse(cfg["build_config"]["config_explicit"])

    def test_build_config_accepts_explicit_value(self):
        cfg = self._load('[build]\nconfig = "Release"\n')
        self.assertEqual("Release", cfg["build_config"]["config"])
        self.assertTrue(cfg["build_config"]["config_explicit"])

    def test_build_config_empty_is_config_error(self):
        for value in ('""', '"  "'):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    self._load("[build]\nconfig = {0}\n".format(value))

    def test_build_config_rejected_in_custom_mode(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[build]\nmode = "command"\ncommand = ["true"]\n'
                       'config = "Release"\n')
        self.assertIn("build.config", str(caught.exception))

    def test_build_config_conflicts_with_build_args_config(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('build_args = ["--config", "Debug"]\n'
                       '[build]\nconfig = "Release"\n')
        self.assertIn("conflicts", str(caught.exception))

    def test_build_config_and_build_args_matching_is_ok(self):
        cfg = self._load('build_args = ["--config", "Release"]\n'
                         '[build]\nconfig = "Release"\n')
        self.assertEqual("Release", cfg["build_config"]["config"])

    # --- CI3-9：[env] 非法变量名/值 ---

    def test_env_rejects_name_with_equals(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[env]\n"A=B" = "x"\n')
        self.assertIn("=", str(caught.exception))

    def test_env_rejects_empty_name(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[env]\n"" = "x"\n')
        self.assertIn("must not be empty", str(caught.exception))

    def test_env_rejects_nul_in_value(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[env]\nX = "a\\u0000b"\n')
        self.assertIn("NUL", str(caught.exception))

    def test_env_rejects_nul_in_name(self):
        with self.assertRaises(ConfigError):
            self._load('[env]\n"a\\u0000b" = "x"\n')

    # --- CI3-9 补充：[test].env 与顶层 [env] 同一校验口径 ---

    def test_test_env_rejects_name_with_equals(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[test]\nframework = "custom"\n'
                       'commands = [["true"]]\n'
                       '[test.env]\n"A=B" = "x"\n')
        self.assertIn("test.env", str(caught.exception))
        self.assertIn("=", str(caught.exception))

    def test_test_env_rejects_nul_in_value(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[test]\nframework = "custom"\n'
                       'commands = [["true"]]\n'
                       '[test.env]\nX = "a\\u0000b"\n')
        self.assertIn("NUL", str(caught.exception))

    def test_test_env_accepts_valid_names(self):
        cfg = self._load('[test]\nframework = "custom"\n'
                         'commands = [["true"]]\n'
                         '[test.env]\n"A B" = "1"\n')
        self.assertEqual({"A B": "1"}, cfg["test"]["env"])

    def test_env_accepts_spaces_and_normal_names(self):
        cfg = self._load('[env]\n"A B" = "1"\nNORMAL_NAME = "2"\n')
        self.assertEqual({"A B": "1", "NORMAL_NAME": "2"}, cfg["env"])

    # --- CI3-10：[output].dir 边界 ---

    def test_output_dir_parent_escape_is_config_error(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('[output]\ndir = "../outside-logs"\n')
        self.assertIn("inside project root", str(caught.exception))

    def test_output_dir_absolute_outside_root_is_config_error(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, outside,
                        ignore_errors=True)
        with self.assertRaises(ConfigError) as caught:
            self._load('[output]\ndir = "{0}"\n'.format(
                str(Path(outside) / "logs").replace("\\", "/")))
        self.assertIn("inside project root", str(caught.exception))

    def test_output_dir_absolute_inside_root_is_ok(self):
        target = self.root / "logs"
        cfg = self._load('[output]\ndir = "{0}"\n'.format(
            str(target).replace("\\", "/")))
        self.assertEqual(str(target), cfg["output"]["dir"])

    # --- clean_paths 的递归 glob：加载期报配置错误 ---

    def test_clean_paths_rejects_recursive_glob(self):
        with self.assertRaises(ConfigError) as caught:
            self._load('clean_paths = ["build/**"]\n')
        message = str(caught.exception)
        self.assertIn("clean_paths", message)
        self.assertIn("**", message)

    def test_clean_paths_rejects_bare_double_star(self):
        with self.assertRaises(ConfigError):
            self._load('clean_paths = ["artifacts/**/*.o"]\n')

    def test_test_project_clean_paths_rejects_recursive_glob(self):
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        with self.assertRaises(ConfigError) as caught:
            self._load(
                '[test_project]\nsource_dir = "tests"\n'
                'clean_paths = ["**/*.o"]\n'
                '[test]\nframework = "ctest"\n')
        self.assertIn("**", str(caught.exception))

    @unittest.skipIf(__import__("os").name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_output_dir_symlink_outside_root_is_config_error(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, outside,
                        ignore_errors=True)
        __import__("os").symlink(outside, str(self.root / "ci-logs"))
        with self.assertRaises(ConfigError) as caught:
            self._load("")
        message = str(caught.exception)
        self.assertIn("inside project root", message)
        # CI3-10 文案：越界的是符号链接解析后的目标，必须同时给出真实路径。
        self.assertIn("resolves to", message)
        self.assertIn(outside, message)

    @unittest.skipIf(__import__("os").name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_output_dir_symlink_inside_root_is_ok(self):
        # 目录链接解析后仍在根内：允许（日志目录是本工具产物目录）。
        target = self.root / "real-logs"
        target.mkdir()
        __import__("os").symlink(target, str(self.root / "ci-logs"))
        cfg = self._load("")
        self.assertEqual(str(self.root / "ci-logs"), cfg["output"]["dir"])

    # --- CI3-11：UNC 项目根 ---

    def test_unc_project_root_rejected_on_windows(self):
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        path = self.root / "ci.toml"
        path.write_text('[project]\nroot = "//server/share/proj"\n',
                        encoding="utf-8")
        with FakeWindowsHost(host, True):
            with self.assertRaises(ConfigError) as caught:
                config.load_config(str(path))
        message = str(caught.exception)
        self.assertIn("UNC", message)
        self.assertIn("net use", message)

    def test_extended_length_prefix_is_not_reported_as_unc(self):
        r"""CI3-11 误报：``\\?\C:\...`` 是合法长路径，不应提示 net use。"""
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        path = self.root / "ci.toml"
        # TOML literal string（单引号）无需转义反斜杠，避免两层转义写错。
        path.write_text(
            "[project]\nroot = '\\\\?\\C:\\no-such-proj'\n",
            encoding="utf-8")
        with FakeWindowsHost(host, True):
            with self.assertRaises(ConfigError) as caught:
                config.load_config(str(path))
        message = str(caught.exception)
        self.assertNotIn("UNC", message)
        self.assertNotIn("net use", message)
        self.assertIn("not a directory", message)

    def test_unc_project_root_allowed_on_posix(self):
        """POSIX 上 ``//`` 是合法的实现定义路径，不做 UNC 限制。"""
        from tests.support.ci.fakes import FakeWindowsHost
        from cxx_tools.common import host
        path = self.root / "ci.toml"
        path.write_text('[project]\nroot = "//server/share/proj"\n',
                        encoding="utf-8")
        with FakeWindowsHost(host, False):
            with self.assertRaises(ConfigError) as caught:
                config.load_config(str(path))
        # POSIX 上按普通路径处理：root 不存在（不是 UNC 专属错误）。
        self.assertNotIn("UNC", str(caught.exception))


class TestConfigNulPaths(unittest.TestCase):
    """TOML 路径字段含 ``\\u0000`` 时得到 ConfigError（V3 回归）。

    TOML 允许 ``\\u0000`` 转义；``os.path.realpath`` 对含 NUL 的字符串抛
    ``ValueError``。旧实现让 ``--check-config`` 以 traceback + 退出码 1
    收场，契约要求配置错误统一 ConfigError + 退出码 2。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "CMakeLists.txt").write_text(
            "project(test CXX)\n", encoding="utf-8")
        self.addCleanup(self._tmp.cleanup)

    def _load(self, text):
        path = self.root / "ci.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def _assert_invalid_path(self, text):
        with self.assertRaises(ConfigError) as caught:
            self._load(text)
        self.assertIn("not a valid path", str(caught.exception))

    def test_nul_build_dir_is_config_error(self):
        self._assert_invalid_path('build_dir = "a\\u0000b"\n')

    def test_nul_output_dir_is_config_error(self):
        self._assert_invalid_path('[output]\ndir = "a\\u0000b"\n')

    def test_nul_clean_path_is_config_error(self):
        self._assert_invalid_path('clean_paths = ["a\\u0000b"]\n')

    def test_nul_test_cwd_is_config_error(self):
        self._assert_invalid_path(
            '[test]\nframework = "ctest"\ncwd = "a\\u0000b"\n')

    def test_nul_test_project_build_dir_is_config_error(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "CMakeLists.txt").write_text(
            "project(t CXX)\n", encoding="utf-8")
        self._assert_invalid_path(
            '[test]\nframework = "ctest"\n'
            '[test_project]\nsource_dir = "tests"\n'
            'build_dir = "a\\u0000b"\n')


if __name__ == "__main__":
    unittest.main()
