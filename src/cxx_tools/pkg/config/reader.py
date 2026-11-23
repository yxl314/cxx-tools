# -*- coding: utf-8 -*-
"""cxx_tools.pkg 的 TOML 配置读取模块。

仅导出 :class:`Config`；解析器对象和转换辅助函数保持私有，
调用方只依赖文档化的访问方法。
"""

import os

from ..support.toml_parser import TomlError, load_file
from ..errors import ConfigError

__all__ = ["Config"]


_DEFAULTS = {
    "project": {
        "name": "",
        "version": "1.0.0",
    },
    "build": {
        "system": "auto",
        "source": ".",
        "build_dir": "build",
        "target": "",
        "project_file": "",
        "binary": "",
        "qmake": "",
        "make": "make",
        "cmake": "cmake",
        "cmake_args": "",
        "make_args": "-j4",
        "lib_dirs": "",
        "no_build": "false",
        # 安装阶段开关：true（默认，保持既有行为）/false（跳过 install，
        # 直接收构建产物）/auto（构建后探测构建系统是否真的有 install 目标）。
        "install": "true",
        # 安装前缀；空值表示平台默认（Windows "/"，POSIX 用 package.install_dir）。
        "install_prefix": "",
    },
    "package": {
        "formats": "tar.gz",
        "install_dir": "",
        "out_dir": "dist",
        "arch": "auto",
        "depends": "",
        "maintainer": "unknown",
        "description": "",
        # rpm spec 的 License 字段；默认保持既有的 Proprietary。其他格式
        # 目前不写许可证元数据，这个键只影响 rpm。
        "license": "Proprietary",
        "files": "",
        "dirs": "",
        "lib_dirs": "",
        "checksums": "true",
        "max_glibc": "",
    },
    "qt": {
        "enabled": "auto",
        "prefix": "",
        # QML 源码目录：传给 windeployqt --qmldir，决定 QtQuick/Controls
        # 等 QML 模块是否随包部署。
        "qmldir": "",
        "plugins": "",
        "translations": "",
        "extra_plugins": "",
        "platform_plugins": "libqxcb.so,libqoffscreen.so,libqminimal.so",
        # Windows 专用：windeployqt 的显式路径/命令名。
        "windeployqt": "",
    },
    "cross": {
        "enabled": "false",
        "toolchain": "",
        "sysroot": "",
        "readelf": "readelf",
        "lib_dirs": "",
        "qmake_spec": "",
        "arch": "",
    },
}


def _as_bool(value):
    """将配置字符串转换为布尔值。

    Args:
        value: 待解析的配置值。

    Returns:
        bool: ``true`` 返回 True，其余返回 False。
    """
    return str(value).strip().lower() == "true"


def _as_list(value):
    """将逗号或分号分隔的配置值转换为去空白的列表。

    Args:
        value: 待解析的配置值。

    Returns:
        list[str]: 去除空白项后的值列表。
    """
    text = (value or "").strip()
    if not text:
        return []
    return [item.strip() for item in text.replace(";", ",").split(",")
            if item.strip()]


def _value_text(value, where):
    """把 TOML 标量/数组归一化为配置内部使用的字符串。

    Args:
        value: TOML 解析出的值。
        where (str): 错误信息里的配置位置。

    Returns:
        str: 文本值；布尔为 ``true``/``false``，数组用逗号连接。

    Raises:
        ConfigError: 值是表等无法归一化的类型。
    """
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return ",".join(_value_text(item, where) for item in value)
    raise ConfigError("config value must be scalar or array: %s" % where)


class Config(object):
    """单个 ``cxx_tools.pkg.toml`` 文件的只读视图。

    相对于配置文件所在目录的路径由 :meth:`path_value` 解析。

    Args:
        path (str): 配置文件路径。
    """

    def __init__(self, path):
        """加载并解析配置文件。

        Args:
            path (str): 配置文件路径。

        Raises:
            ConfigError: 配置文件不存在、读不出来、TOML 语法有误，或存在
                未知段/键。
        """
        self._path = os.path.abspath(path)
        self.base_dir = os.path.dirname(self._path)
        if not os.path.isfile(self._path):
            raise ConfigError("config not found: %s" % self._path)
        try:
            raw = load_file(self._path)
        except TomlError as exc:
            raise ConfigError("config is malformed: %s: %s" % (self._path, exc))
        except OSError as exc:
            raise ConfigError("config could not be read: %s: %s"
                              % (self._path, exc))
        self._data = {}
        self._unknown = []
        self._load(raw)
        self._reject_unknown()

    def _load(self, raw):
        """把 TOML 顶层表转换为字符串配置表。

        Args:
            raw (dict): TOML 解析结果。
        """
        for section, values in raw.items():
            if section not in _DEFAULTS or not isinstance(values, dict):
                self._unknown.append("unknown config section: %s" % section)
                continue
            self._data[section] = {}
            for key, value in values.items():
                where = "%s.%s" % (section, key)
                if key not in _DEFAULTS[section]:
                    self._unknown.append("unknown config key: %s" % where)
                    continue
                self._data[section][key] = _value_text(value, where)

    def _reject_unknown(self):
        """未知段/键一律报配置错误。"""
        if self._unknown:
            raise ConfigError("; ".join(self._unknown))

    @property
    def path(self):
        """返回配置文件的绝对路径。

        Returns:
            str: 配置文件的绝对路径。
        """
        return self._path

    @property
    def name(self):
        """返回项目名称。

        Returns:
            str: 配置中的项目名称；未配置时返回空字符串。
        """
        return self.get("project", "name")

    @property
    def version(self):
        """返回项目版本。

        Returns:
            str: 配置中的版本；未配置或显式空值（按"未设置"处理）时返回
                内置默认值。
        """
        return self.get("project", "version") or _DEFAULTS["project"]["version"]

    def get(self, section, key, default=None):
        """读取去除首尾空白后的字符串配置值。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            default (str): 可选的显式默认值；省略时使用内置默认值。

        Returns:
            str: 配置值、显式默认值或内置默认值。
        """
        if key in self._data.get(section, {}):
            return self._data[section][key].strip()
        if default is not None:
            return default
        return _DEFAULTS.get(section, {}).get(key, "")

    def get_bool(self, section, key, default=False):
        """按 TOML 布尔值读取配置。

        显式空值按"未设置"处理，回退该键的默认值；没有默认值时返回
        ``default``。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            default (bool): 配置项缺失且没有内置默认值时的布尔值。

        Returns:
            bool: 解析后的布尔值。
        """
        value = self.get(section, key, "")
        if not value:
            value = _DEFAULTS.get(section, {}).get(key, "")
        if not value:
            return bool(default)
        return _as_bool(value)

    def get_list(self, section, key):
        """读取 TOML 数组或逗号/分号分隔的配置列表。

        显式空值按"未设置"处理：有内置默认值的键（例如 ``platform_plugins``）
        回退默认列表，其余返回空列表。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。

        Returns:
            list[str]: 去除空白项后的值列表。
        """
        value = self.get(section, key, "")
        if not value:
            value = _DEFAULTS.get(section, {}).get(key, "")
        return _as_list(value)

    def path_value(self, section, key, default=""):
        """读取路径配置，并把相对路径解析到配置文件目录。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            default (str): 配置项缺失或显式空值时使用的默认路径。

        Returns:
            str: 绝对路径；配置项和默认值都为空时返回空字符串。
        """
        value = self.get(section, key, default)
        if not value:
            value = default
        if not value:
            return ""
        if os.path.isabs(value):
            return value
        return os.path.normpath(os.path.join(self.base_dir, value))
