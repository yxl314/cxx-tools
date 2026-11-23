# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.config.reader`` 的单元测试：公开的 Config 访问契约。"""

import contextlib
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fs import write_bytes, write_text

from cxx_tools.pkg import Config, ConfigError


class TestReader(unittest.TestCase):
    """Config 的属性、访问器、默认值与错误收敛。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-reader-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "cxx_tools.pkg.toml")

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

    def test_get_returns_raw_toml_string(self):
        """get() 返回 TOML 原始字符串，不做类型转换。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'formats= "tar.gz,deb"\nchecksums= false\n')
        self.assertEqual("tar.gz,deb", config.get("package", "formats"))
        self.assertEqual("false", config.get("package", "checksums"))

    def test_get_returns_explicit_default(self):
        """get() 对缺失键返回调用方给出的默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("fallback", config.get("build", "missing", "fallback"))

    def test_get_bool_parses_toml_booleans(self):
        """get_bool 只把 TOML true 解析为真。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n')
        self.assertTrue(config.get_bool("build", "no_build"))
        self.assertFalse(config.get_bool("cross", "enabled"))

    def test_get_bool_uses_key_default_for_empty_value(self):
        """显式空值按"未设置"处理，回退该键默认值。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\nchecksums= ""\n')
        self.assertTrue(config.get_bool("package", "checksums", True))
        self.assertTrue(config.get_bool("package", "checksums"))

    def test_get_list_splits_comma_and_semicolon(self):
        """get_list 同时接受逗号与分号分隔。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'formats= "tar.gz, deb; rpm"\n')
        self.assertEqual(["tar.gz", "deb", "rpm"],
                         config.get_list("package", "formats"))

    def test_get_list_uses_key_default_for_empty_value(self):
        """显式空列表回退该键默认值（platform_plugins 的三插件）。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[qt]\nplatform_plugins= ""\n')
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
        with mock.patch("cxx_tools.pkg.support.toml_parser.open",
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


    def test_toml_native_values_are_normalized(self):
        """TOML 布尔/数组/整数直接可用，数组归一化为逗号列表。"""
        with open(self.path, "w", encoding="utf-8") as stream:
            stream.write(
                '[project]\nname= "demo"\nversion= "2"\n\n'
                '[package]\nformats= ["tar.gz", "deb"]\n'
                'checksums= true\n')
        config = Config(self.path)
        self.assertEqual("2", config.version)
        self.assertEqual(["tar.gz", "deb"], config.get_list("package", "formats"))
        self.assertTrue(config.get_bool("package", "checksums"))

    def test_get_bool_missing_key_returns_caller_default(self):
        """缺键且无内置默认值时返回调用方给的默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertTrue(config.get_bool("missing", "flag", True))
        self.assertFalse(config.get_bool("missing", "flag"))

    def test_build_install_keys_have_builtin_defaults(self):
        """[build] install/install_prefix 有内置默认值，缺省即保持既有安装行为。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("true", config.get("build", "install"))
        self.assertEqual("", config.get("build", "install_prefix"))

    def test_build_install_keys_are_known(self):
        """[build] install/install_prefix 是已知键。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\ninstall= "auto"\n'
            'install_prefix= "/opt/stage"\n')
        self.assertEqual("auto", config.get("build", "install"))


if __name__ == "__main__":
    unittest.main()
