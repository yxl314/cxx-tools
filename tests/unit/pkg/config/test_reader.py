# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.config.reader`` 的单元测试：公开的 Config 访问契约。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock


from tests.support.pkg.fs import write_bytes, write_text

from cxx_tools.common.process import split_args
from cxx_tools.pkg import Config, ConfigError


class TestReader(unittest.TestCase):
    """Config 的属性、访问器、默认值与错误收敛。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-reader-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "cxx_pkg.toml")

    def _config(self, text=None):
        """写一份配置并加载。"""
        if text is not None:
            write_text(self.path, text)
        return Config(self.path)

    def test_path_property_returns_absolute_path(self):
        """path 返回配置文件的绝对路径。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual(self.path, config.path)

    def test_base_dir_property_is_config_directory(self):
        """base_dir 是配置文件所在目录，相对路径据此解析。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual(self.tmp, config.base_dir)

    def test_name_property_reads_project_name(self):
        """name 返回 [project] name。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("demo", config.name)

    def test_get_returns_string_field(self):
        """get() 返回字符串字段并去除首尾空白。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'description= " demo app "\nlicense= "MIT"\n')
        self.assertEqual("demo app", config.get("package", "description"))
        self.assertEqual("MIT", config.get("package", "license"))

    def test_get_returns_explicit_default(self):
        """get() 对未声明键返回调用方给出的默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("fallback", config.get("build", "missing", "fallback"))

    def test_get_rejects_typed_accessors(self):
        """get() 不负责把布尔/列表字段伪装成字符串。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            '[package]\nformats= ["tar.gz"]\n')
        with self.assertRaises(ValueError):
            config.get("build", "no_build")
        with self.assertRaises(ValueError):
            config.get("package", "formats")

    def test_get_bool_reads_native_booleans(self):
        """get_bool 只接受 TOML 布尔值。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n')
        self.assertTrue(config.get_bool("build", "no_build"))
        self.assertFalse(config.get_bool("cross", "enabled"))

    def test_get_bool_uses_builtin_default(self):
        """缺键时使用该键的内置默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertTrue(config.get_bool("package", "checksums"))
        self.assertFalse(config.get_bool("build", "no_build"))

    def test_get_bool_missing_key_returns_caller_default(self):
        """未声明的键返回调用方给的默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertTrue(config.get_bool("missing", "flag", True))
        self.assertFalse(config.get_bool("missing", "flag"))

    def test_get_list_reads_arrays(self):
        """get_list 只接受 TOML 数组。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'formats= ["tar.gz", "deb"]\n')
        self.assertEqual(["tar.gz", "deb"],
                         config.get_list("package", "formats"))

    def test_get_list_explicit_empty_array_is_empty(self):
        """显式空数组表示真正的空列表，不回退默认值。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[qt]\nplatform_plugins= []\n')
        self.assertEqual([], config.get_list("qt", "platform_plugins"))

    def test_get_list_uses_default_when_missing(self):
        """缺键时使用该键的内置默认列表。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual(
            ["libqxcb.so", "libqoffscreen.so", "libqminimal.so"],
            config.get_list("qt", "platform_plugins"))

    def test_path_value_resolves_relative_to_config(self):
        """path_value 把相对路径解析到配置文件目录。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsource= "src"\n')
        self.assertEqual(os.path.join(self.tmp, "src"),
                         config.path_value("build", "source"))
        self.assertEqual(os.path.join(self.tmp, "fallback"),
                         config.path_value("build", "missing", "fallback"))

    def test_path_value_returns_empty_when_unset(self):
        """path_value 在配置与默认值都为空时返回空字符串。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("", config.path_value("build", "binary"))

    def test_version_uses_default_when_missing(self):
        """缺省版本回退内置默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("1.0.0", config.version)

    def test_version_uses_default_when_explicit_empty(self):
        """显式空版本按"未设置"处理，不产生空版本号。"""
        config = self._config('[project]\nname= "demo"\nversion= ""\n')
        self.assertEqual("1.0.0", config.version)

    def test_package_license_defaults_to_proprietary(self):
        """[package] license 缺省为 Proprietary，保持既有 rpm 行为。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("Proprietary", config.get("package", "license"))

    def test_package_license_uses_configured_value(self):
        """[package] license 可配置，供 rpm spec 使用。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\nlicense= "MIT"\n')
        self.assertEqual("MIT", config.get("package", "license"))

    def test_get_reads_utf8_value(self):
        """UTF-8 配置值按 UTF-8 读取，不受进程 locale 影响。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\ndescription= "中文描述"\n')
        self.assertEqual("中文描述",
                         config.get("package", "description"))

    def test_config_accepts_utf8_bom(self):
        """带 UTF-8 BOM 的配置文件同样能按配置读取。"""
        path = write_bytes(
            self.path,
            b"\xef\xbb\xbf" + b'[project]\nname= "demo"\n')
        self.assertEqual("demo", Config(path).name)

    def test_missing_file_raises_config_error(self):
        """配置不存在抛 ConfigError，而不是裸 OSError。"""
        with self.assertRaises(ConfigError):
            Config(os.path.join(self.tmp, "absent.toml"))

    def test_unreadable_file_raises_config_error(self):
        """文件存在但读不出来（IO 错误）同样收敛成 ConfigError。"""
        write_text(self.path, '[project]\nname= "demo"\n')
        with mock.patch("cxx_tools.common.toml.open",
                        side_effect=OSError("denied"), create=True):
            with self.assertRaises(ConfigError):
                Config(self.path)

    def test_duplicate_table_raises_config_error_with_line(self):
        """重复表头是配置错误，错误信息含表名与行号（不再误报重复键）。"""
        path = write_text(
            self.path,
            '[project]\nname= "demo"\n\n[project]\nversion= "2.0.0"\n')
        with self.assertRaises(ConfigError) as caught:
            Config(path)
        message = str(caught.exception)
        self.assertIn("duplicate table definition: project", message)
        self.assertIn("line 4", message)
        self.assertNotIn("duplicate key", message)

    def test_malformed_toml_raises_config_error(self):
        """TOML 语法错误收敛成 ConfigError。"""
        path = write_text(os.path.join(self.tmp, "broken.toml"),
                          '[project\nname= "broken"\n')
        with self.assertRaises(ConfigError):
            Config(path)

    def test_non_utf8_file_raises_config_error(self):
        """非 UTF-8 配置按 ConfigError 报出，而不是解码异常。"""
        path = os.path.join(self.tmp, "binary.toml")
        with open(path, "wb") as stream:
            stream.write(b"[project]\nname = \xff\n")
        with self.assertRaises(ConfigError):
            Config(path)

    def test_unknown_section_raises_config_error(self):
        """未知配置段一律报配置错误。"""
        with self.assertRaises(ConfigError):
            self._config(
                '[project]\nname= "demo"\n\n[unknown]\nvalue= "1"\n')

    def test_unknown_key_raises_config_error(self):
        """未知配置键一律报配置错误。"""
        with self.assertRaises(ConfigError):
            self._config(
                '[project]\nname= "demo"\n\n[build]\ntargt= "typo"\n')

    def test_get_api_has_no_get_path_alias(self):
        """公开 API 没有 get_path 同义入口，避免两个访问器漂移。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertFalse(hasattr(config, "get_path"))

    def test_toml_native_values_are_used_directly(self):
        """TOML 布尔/数组/整数直接可用。"""
        with open(self.path, "w", encoding="utf-8") as stream:
            stream.write(
                '[project]\nname= "demo"\nversion= "2"\n\n'
                '[package]\nformats= ["tar.gz", "deb"]\n'
                'checksums= true\n')
        config = Config(self.path)
        self.assertEqual("2", config.version)
        self.assertEqual(["tar.gz", "deb"], config.get_list("package", "formats"))
        self.assertTrue(config.get_bool("package", "checksums"))

    def test_string_values_for_typed_keys_are_rejected(self):
        """布尔/列表键的字符串写法（旧习惯）在加载期报配置错误。"""
        cases = [
            '[project]\nname= "demo"\n\n[build]\nno_build= "true"\n',
            '[project]\nname= "demo"\n\n[package]\nchecksums= "false"\n',
            '[project]\nname= "demo"\n\n[package]\nformats= "tar.gz,deb"\n',
            '[project]\nname= "demo"\n\n[package]\nfiles= "a:b"\n',
            '[project]\nname= "demo"\n\n[cross]\nenabled= "false"\n',
        ]
        for text in cases:
            with self.assertRaises(ConfigError, msg=text):
                self._config(text)

    def test_unknown_tables_in_list_values_are_rejected(self):
        """列表元素必须是字符串，不能是内联表。"""
        with self.assertRaises(ConfigError):
            self._config(
                '[project]\nname= "demo"\n\n[package]\n'
                'formats= [{ name = "x" }]\n')

    def test_build_install_keys_have_builtin_defaults(self):
        """[build] install/install_prefix 有内置默认值，缺省即保持既有安装行为。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("true", config.get("build", "install"))
        self.assertEqual("", config.get("build", "install_prefix"))

    def test_choice_keys_accept_bool_or_auto(self):
        """三态开关接受 TOML 布尔或 "auto"。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\ninstall= false\n'
            '[qt]\nenabled= "auto"\n')
        self.assertEqual("false", config.get_choice("build", "install"))
        self.assertEqual("auto", config.get_choice("qt", "enabled"))

    def test_choice_keys_reject_other_strings(self):
        """三态开关不再接受 "off"/"no" 这类自由字符串。"""
        for text in ('[build]\ninstall= "off"\n',
                     '[qt]\nenabled= "no"\n'):
            with self.assertRaises(ConfigError, msg=text):
                self._config('[project]\nname= "demo"\n\n' + text)

    def test_depends_is_a_string_array(self):
        """[package].depends 是字符串数组。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'depends= ["libc6 (>= 2.17)", "libstdc++6"]\n')
        self.assertEqual(["libc6 (>= 2.17)", "libstdc++6"],
                         config.get_list("package", "depends"))


class TestCommonConfig(unittest.TestCase):
    """同目录 cxx_tools.toml 补齐 [build] 段缺失键，显式配置优先。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-common-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "cxx_pkg.toml")
        self.common_path = os.path.join(self.tmp, "cxx_tools.toml")

    def _config(self, text='[project]\nname = "demo"\n'):
        """写工具配置并加载。"""
        write_text(self.path, text)
        return Config(self.path)

    def _write_common(self, text):
        """写同目录公共配置。"""
        write_text(self.common_path, text)

    def test_common_values_fill_missing_build_keys(self):
        """build_dir/工具/参数数组从公共配置继承。"""
        self._write_common(
            'build_dir = "build/shared"\n'
            'cmake = "cmake-custom"\n'
            'qmake = "qmake-custom"\n'
            'make = "make-custom"\n'
            'cmake_args = ["-DCMAKE_BUILD_TYPE=Release", "-DA=1"]\n'
            'make_args = ["VERBOSE=1"]\n')
        config = self._config()
        self.assertEqual(
            os.path.join(self.tmp, "build", "shared"),
            config.path_value("build", "build_dir", "build"))
        self.assertEqual("cmake-custom", config.get("build", "cmake"))
        self.assertEqual("qmake-custom", config.get("build", "qmake"))
        self.assertEqual("make-custom", config.get("build", "make"))
        self.assertEqual("-DCMAKE_BUILD_TYPE=Release -DA=1",
                         config.get("build", "cmake_args"))
        self.assertEqual(["VERBOSE=1"],
                         split_args(config.get("build", "make_args")))

    def test_common_args_round_trip_through_split_args(self):
        """参数数组渲染成文本后，split_args 还原出同样的参数。"""
        self._write_common(
            'cmake_args = ["-DFOO=a b", "-DBAR=1"]\n'
            'make_args = []\n')
        config = self._config()
        self.assertEqual(["-DFOO=a b", "-DBAR=1"],
                         split_args(config.get("build", "cmake_args")))
        self.assertEqual([], split_args(config.get("build", "make_args")))

    def test_common_args_render_as_windows_arg_text(self):
        """Windows 上参数数组按 CommandLineToArgvW 规则渲染并可还原。"""
        from cxx_tools.common.process import _split_windows_args
        from cxx_tools.pkg.config import reader
        values = ["-DFOO=a b", "C:\\Qt\\6", 'say"hi']
        with mock.patch.object(reader.host, "is_windows", return_value=True):
            text = reader._args_text(values)
        self.assertEqual(values, _split_windows_args(text))

    def test_explicit_keys_win_over_common(self):
        """工具配置显式写出的键优先于公共配置。"""
        self._write_common(
            'build_dir = "build/shared"\ncmake = "common-cmake"\n'
            'cmake_args = ["-DCOMMON=1"]\nmake_args = ["COMMON=1"]\n')
        config = self._config(
            '[project]\nname = "demo"\n\n[build]\n'
            'build_dir = "build/mine"\ncmake = "mine-cmake"\n'
            'cmake_args = "-DMINE=1"\nmake_args = ""\n')
        self.assertEqual(
            os.path.join(self.tmp, "build", "mine"),
            config.path_value("build", "build_dir", "build"))
        self.assertEqual("mine-cmake", config.get("build", "cmake"))
        self.assertEqual("-DMINE=1", config.get("build", "cmake_args"))
        self.assertEqual("", config.get("build", "make_args"))

    def test_common_absent_keeps_existing_defaults(self):
        """没有公共配置时默认值不变。"""
        config = self._config()
        self.assertEqual(
            os.path.join(self.tmp, "build"),
            config.path_value("build", "build_dir", "build"))
        self.assertEqual("cmake", config.get("build", "cmake"))
        self.assertEqual("", config.get("build", "qmake"))
        self.assertEqual("make", config.get("build", "make"))
        self.assertEqual("", config.get("build", "cmake_args"))
        self.assertEqual("-j4", config.get("build", "make_args"))

    def test_invalid_common_raises_with_path_and_key(self):
        """公共配置非法时报配置错误，信息含文件路径与键名。"""
        self._write_common("unknown_key = 1\n")
        with self.assertRaises(ConfigError) as caught:
            self._config()
        message = str(caught.exception)
        self.assertIn("unknown_key", message)
        self.assertIn(self.common_path, message)


if __name__ == "__main__":
    unittest.main()
