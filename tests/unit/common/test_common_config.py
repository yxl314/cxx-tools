# -*- coding: utf-8 -*-
"""公共配置 ``cxx_tools.toml`` 读取层的单元测试。

覆盖：文件不存在=空设置、合法平铺加载、未知键/类型/空元素严格报错、
``clang_tidy`` 的字符串/数组两种写法，以及只读访问接口的副本语义。
"""

import os
import shutil
import tempfile
import unittest

from cxx_tools.common.config import (COMMON_CONFIG_KEYS,
                                     COMMON_CONFIG_NAME, CommonConfig,
                                     load_common_config)
from cxx_tools.common.errors import ConfigError
from tests.support.pkg.fs import write_text


class TestLoadCommonConfig(unittest.TestCase):
    """load_common_config 的发现、校验与错误收敛。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-common-config-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # 工具配置文件本身不重要，公共配置只按它的目录查找。
        self.tool_path = os.path.join(self.tmp, "ci.toml")
        write_text(self.tool_path, "")

    def _write_common(self, text):
        """写同目录公共配置并返回绝对路径。"""
        return write_text(
            os.path.join(self.tmp, COMMON_CONFIG_NAME), text)

    def _load(self):
        """加载当前公共配置。"""
        return load_common_config(self.tool_path)

    def test_name_constant_matches_documented_file(self):
        """公共配置文件名固定为 cxx_tools.toml。"""
        self.assertEqual("cxx_tools.toml", COMMON_CONFIG_NAME)

    def test_missing_file_is_empty_config(self):
        """公共配置不存在=空设置，不报错。"""
        common = self._load()
        self.assertIsInstance(common, CommonConfig)
        self.assertIsNone(common.path)
        self.assertFalse(common.has("build_dir"))
        self.assertEqual("fallback", common.get("build_dir", "fallback"))
        self.assertEqual(["builtin"], common.string_list("cmake_args",
                                                         ["builtin"]))
        self.assertEqual(4, common.integer("jobs", 4))

    def test_none_path_is_empty_config(self):
        """没有工具配置文件时也是空设置。"""
        self.assertIsNone(load_common_config(None).path)

    def test_accepts_pathlike_tool_config(self):
        """工具配置路径可以是 pathlib.Path。"""
        from pathlib import Path
        self._write_common('build_dir = "build"\n')
        self.assertEqual(
            os.path.join(self.tmp, "cxx_tools.toml"),
            load_common_config(Path(self.tool_path)).path)

    def test_loads_all_allowed_flat_keys(self):
        """合法平铺配置按类型读取；clang_tidy 数组保持候选列表。"""
        self._write_common(
            'build_dir = "build/shared"\n'
            'cmake = "/opt/bin/cmake"\n'
            'qmake = "qmake-qt5"\n'
            'make = "gmake"\n'
            'cmake_args = ["-DCMAKE_BUILD_TYPE=Release", "-DA=1"]\n'
            'qmake_args = ["-after", "CONFIG-=precompile_header"]\n'
            'make_args = ["VERBOSE=1"]\n'
            'jobs = 8\n'
            'clang_tidy = ["clang-tidy-18", "clang-tidy"]\n')
        common = self._load()
        self.assertEqual(os.path.join(self.tmp, COMMON_CONFIG_NAME),
                         common.path)
        self.assertEqual("build/shared", common.get("build_dir"))
        self.assertEqual("/opt/bin/cmake", common.string("cmake", "x"))
        self.assertEqual("qmake-qt5", common.get("qmake"))
        self.assertEqual("gmake", common.get("make"))
        self.assertEqual(["-DCMAKE_BUILD_TYPE=Release", "-DA=1"],
                         common.string_list("cmake_args"))
        self.assertEqual(["-after", "CONFIG-=precompile_header"],
                         common.string_list("qmake_args"))
        self.assertEqual(["VERBOSE=1"], common.string_list("make_args"))
        self.assertEqual(8, common.integer("jobs", 4))
        self.assertEqual(["clang-tidy-18", "clang-tidy"],
                         common.string_or_list("clang_tidy"))

    def test_clang_tidy_single_string_is_one_candidate(self):
        """clang_tidy 字符串等价于单元素候选列表。"""
        self._write_common('clang_tidy = "clang-tidy-17"\n')
        self.assertEqual(["clang-tidy-17"],
                         self._load().string_or_list("clang_tidy"))

    def test_allowed_keys_table_is_documented_set(self):
        """允许键集合固定：只放至少两个工具用得到的 9 个键。"""
        self.assertEqual(
            {"build_dir", "cmake", "qmake", "make", "cmake_args",
             "qmake_args", "make_args", "jobs", "clang_tidy"},
            set(COMMON_CONFIG_KEYS))

    def test_unknown_key_reports_path_and_key(self):
        """未知键报错，信息含公共配置文件路径与键名。"""
        self._write_common('unknown_key = 1\n')
        with self.assertRaises(ConfigError) as caught:
            self._load()
        message = str(caught.exception)
        self.assertIn("unknown_key", message)
        self.assertIn(os.path.join(self.tmp, COMMON_CONFIG_NAME), message)

    def test_wrong_scalar_types_report_path_and_key(self):
        """字符串/整数键的类型错误一律报配置错误。"""
        cases = (
            ('build_dir = 1\n', "build_dir", "string"),
            ('cmake = ["cmake"]\n', "cmake", "string"),
            ('qmake = true\n', "qmake", "string"),
            ('make = 1.5\n', "make", "string"),
            ('jobs = "4"\n', "jobs", "integer"),
            ('jobs = true\n', "jobs", "integer"),
            ('cmake_args = "-DA=1"\n', "cmake_args", "list"),
            ('make_args = [1]\n', "make_args", "string"),
            ('clang_tidy = 4\n', "clang_tidy", "string"),
            ('clang_tidy = [""]\n', "clang_tidy", "empty"),
        )
        for text, key, fragment in cases:
            with self.subTest(text=text):
                self._write_common(text)
                with self.assertRaises(ConfigError) as caught:
                    self._load()
                message = str(caught.exception)
                self.assertIn(key, message)
                self.assertIn(fragment, message)
                self.assertIn(COMMON_CONFIG_NAME, message)

    def test_empty_list_elements_report_index(self):
        """数组元素非空；错误信息带键名与下标。"""
        for text in ('cmake_args = ["-DA=1", ""]\n',
                     'qmake_args = ["  "]\n',
                     'make_args = ["a", " \\t"]\n'):
            with self.subTest(text=text):
                self._write_common(text)
                with self.assertRaises(ConfigError) as caught:
                    self._load()
                message = str(caught.exception)
                self.assertIn("[", message)
                self.assertIn("must not be empty", message)

    def test_empty_strings_are_rejected(self):
        """字符串键显式空值没有意义，按配置错误拒绝。"""
        for text, key in (('build_dir = ""\n', "build_dir"),
                          ('make = "  "\n', "make"),
                          ('clang_tidy = ""\n', "clang_tidy")):
            with self.subTest(text=text):
                self._write_common(text)
                with self.assertRaises(ConfigError) as caught:
                    self._load()
                self.assertIn(key, str(caught.exception))

    def test_jobs_must_be_positive(self):
        """jobs 必须是 >= 1 的正整数。"""
        for value in ("0", "-1"):
            with self.subTest(value=value):
                self._write_common("jobs = {0}\n".format(value))
                with self.assertRaises(ConfigError) as caught:
                    self._load()
                self.assertIn("must be >= 1", str(caught.exception))

    def test_nested_section_is_rejected(self):
        """公共配置不支持分节：分节名会被当成未知键拒绝。"""
        self._write_common('[build]\nbuild_dir = "build"\n')
        with self.assertRaises(ConfigError) as caught:
            self._load()
        message = str(caught.exception)
        self.assertIn("build", message)
        self.assertIn("unknown key", message)

    def test_nested_table_under_allowed_key_is_rejected(self):
        """允许键的值也不能是表（无嵌套）。"""
        self._write_common('[build_dir]\npath = "build"\n')
        with self.assertRaises(ConfigError) as caught:
            self._load()
        self.assertIn("build_dir", str(caught.exception))
        self.assertIn("must be a string", str(caught.exception))

    def test_invalid_toml_reports_file_path(self):
        """TOML 语法错误沿用 load_toml 的错误文案（含文件路径）。"""
        self._write_common("build_dir = [\n")
        with self.assertRaises(ConfigError) as caught:
            self._load()
        self.assertIn(COMMON_CONFIG_NAME, str(caught.exception))

    def test_get_returns_copy_of_list_values(self):
        """列表值读取是副本，调用方修改不会污染后续读取。"""
        self._write_common('cmake_args = ["-DA=1"]\n')
        common = self._load()
        common.get("cmake_args").append("-DB=2")
        common.string_list("cmake_args").append("-DC=3")
        self.assertEqual(["-DA=1"], common.get("cmake_args"))

    def test_repr_lists_keys_and_path(self):
        """repr 便于排查，包含路径与已配置键。"""
        self._write_common('jobs = 2\n')
        text = repr(self._load())
        self.assertIn("jobs", text)
        self.assertIn(COMMON_CONFIG_NAME, text)


if __name__ == "__main__":
    unittest.main()
