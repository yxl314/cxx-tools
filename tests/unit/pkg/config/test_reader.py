# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.config.reader`` 的单元测试：公开的 Config 访问契约。"""

import os
import shutil
import tempfile
import unittest
import unittest.mock as mock


from tests.support.pkg.fs import write_bytes, write_text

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
        """base_dir 是配置文件所在目录，仅用于解析 project.root。"""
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

    def test_get_rejects_undeclared_keys(self):
        """get() 只接受 schema 中声明的键。"""
        config = self._config('[project]\nname= "demo"\n')
        with self.assertRaises(ValueError):
            config.get("build", "missing")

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

    def test_get_int_reads_native_integers(self):
        """get_int 只接受 TOML 整数，缺键用内置默认值。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\njobs= 2\n')
        self.assertEqual(2, config.get_int("build", "jobs"))
        default = self._config('[project]\nname= "demo"\n')
        self.assertEqual(4, default.get_int("build", "jobs"))
        with self.assertRaises(ConfigError):
            self._config('[project]\nname= "demo"\n\n[build]\njobs= 0\n')
        with self.assertRaises(ConfigError):
            self._config('[project]\nname= "demo"\n\n[build]\njobs= "4"\n')

    def test_get_bool_uses_builtin_default(self):
        """缺键时使用该键的内置默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertTrue(config.get_bool("package", "checksums"))
        self.assertFalse(config.get_bool("build", "no_build"))

    def test_get_bool_rejects_undeclared_keys(self):
        """get_bool() 只接受 schema 中声明的布尔键。"""
        config = self._config('[project]\nname= "demo"\n')
        with self.assertRaises(ValueError):
            config.get_bool("missing", "flag")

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

    def test_path_value_resolves_relative_to_project_root(self):
        """path_value 把相对路径解析到 project.root。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsource= "src"\n')
        self.assertEqual(os.path.join(self.tmp, "src"),
                         config.path_value("build", "source"))
        with self.assertRaises(ValueError):
            config.path_value("build", "missing", "fallback")

    def test_path_value_uses_root_from_config_directory(self):
        """配置在子目录时，路径仍相对 project.root。"""
        config_dir = os.path.join(self.tmp, "configs")
        os.makedirs(config_dir)
        path = write_text(
            os.path.join(config_dir, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nroot= ".."\n\n'
            '[build]\nsource= "src"\n')
        config = Config(path)
        self.assertEqual(self.tmp, config.root)
        self.assertEqual(os.path.join(self.tmp, "src"),
                         config.path_value("build", "source"))

    def test_root_is_config_directory_by_default(self):
        """未写 project.root 时，项目根就是配置文件目录。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual(self.tmp, config.root)

    def test_missing_project_root_raises(self):
        """project.root 不存在时按配置错误处理。"""
        with self.assertRaises(ConfigError):
            self._config('[project]\nname= "demo"\nroot= "missing"\n')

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
        """[build] install/install_prefix 有内置默认值。"""
        config = self._config('[project]\nname= "demo"\n')
        self.assertEqual("auto", config.get("build", "install"))
        self.assertEqual("", config.get("build", "install_prefix"))

    def test_choice_keys_accept_bool_or_auto(self):
        """三态开关接受 TOML 布尔或 "auto"。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\ninstall= false\n'
            '[qt]\nenabled= "auto"\n')
        self.assertEqual("false", config.get_choice("build", "install"))
        self.assertEqual("auto", config.get_choice("qt", "enabled"))

    def test_qt_enabled_rejects_true_and_other_strings(self):
        """[qt].enabled 只接受 false/auto；true 与 auto 同义，不接受。"""
        for value in ("true", "no", '"off"'):
            text = '[qt]\nenabled= %s\n' % value
            with self.assertRaises(ConfigError, msg=text):
                self._config('[project]\nname= "demo"\n\n' + text)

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


if __name__ == "__main__":
    unittest.main()
