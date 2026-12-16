# -*- coding: utf-8 -*-
"""cxx_tools.pkg 的 TOML 配置读取模块。

仅导出 :class:`Config`。配置文件的读取、字段位置与类型校验统一由
:mod:`cxx_tools.common.config` 提供：

- ``load_toml`` 负责读文件，文件缺失/读不出来/TOML 非法都报 ``ConfigError``；
- 已知键在加载期按 TOML 原生类型严格校验：布尔键只接受 ``true``/``false``，
  列表键只接受字符串数组，整数键只接受整数；``"true"``、``"1,2"`` 这类
  字符串按类型错误拒绝；
- 未知配置段/键一律报 ``ConfigError``；
- ``[build].install`` 接受 TOML 布尔或字符串 ``"auto"``，``[qt].enabled``
  只接受 ``false`` 或 ``"auto"``，都通过 :meth:`Config.get_choice` 读取。

加载后保存原生值：调用方按需用 ``get``/``get_bool``/``get_list``/
``get_choice``/``path`` 取值。显式空字符串按原值保留，由调用方按
字段语义回退默认值；显式空数组表示真正的空列表。
"""

import os

from ...common.cli import DEFAULT_JOBS
from ...common.config import Reader, load_toml
from ...common.paths import resolve
from ...common.errors import ConfigError

__all__ = ["Config"]


# 每个配置段的键 → (类型, 默认值)。类型决定加载期的严格校验与访问器口径：
#   string  标量字符串
#   bool    TOML 布尔
#   list    字符串数组
#   switch  TOML 布尔或字符串 "auto"（三态开关）
#   auto_false 只接受 false 或 "auto"（用于无需 true 的开关）
_SCHEMA = {
    "project": {
        "name": ("string", ""),
        "version": ("string", "1.0.0"),
        # 唯一相对配置文件目录解析的引导字段；其余路径相对它解析。
        "root": ("string", "."),
    },
    "build": {
        "system": ("string", "auto"),
        "source": ("string", "."),
        "build_dir": ("string", "build"),
        "target": ("string", ""),
        "project_file": ("string", ""),
        "binary": ("string", ""),
        "qmake": ("string", ""),
        "make": ("string", ""),
        "cmake": ("string", "cmake"),
        "jobs": ("int", DEFAULT_JOBS),
        "cmake_args": ("string", ""),
        "make_args": ("string", ""),
        "lib_dirs": ("list", []),
        "no_build": ("bool", False),
        # 安装阶段开关：auto（默认，探测 install 目标）/true（安装必须成功）/
        # false（跳过安装，直接收构建产物）。
        "install": ("switch", "auto"),
        # 安装前缀；空值表示平台默认（Windows "/"，POSIX 用 package.install_dir）。
        "install_prefix": ("string", ""),
    },
    "package": {
        "formats": ("list", ["tar.gz"]),
        "install_dir": ("string", ""),
        "out_dir": ("string", "dist"),
        "arch": ("string", "auto"),
        "depends": ("list", []),
        "maintainer": ("string", "unknown"),
        "description": ("string", ""),
        # rpm spec 的 License 字段；默认 Proprietary。其他格式
        # 目前不写许可证元数据，这个键只影响 rpm。
        "license": ("string", "Proprietary"),
        "files": ("list", []),
        "dirs": ("list", []),
        "lib_dirs": ("list", []),
        "checksums": ("bool", True),
        "max_glibc": ("string", ""),
    },
    "qt": {
        "enabled": ("auto_false", "auto"),
        "prefix": ("string", ""),
        # QML 源码目录：传给 windeployqt --qmldir，决定 QtQuick/Controls
        # 等 QML 模块是否随包部署。
        "qmldir": ("string", ""),
        "plugins": ("string", ""),
        "translations": ("string", ""),
        "extra_plugins": ("list", []),
        "platform_plugins": (
            "list",
            ["libqxcb.so", "libqoffscreen.so", "libqminimal.so"]),
        # Windows 专用：windeployqt 的显式路径/命令名。
        "windeployqt": ("string", ""),
        # macOS 专用：macdeployqt 的显式路径/命令名。
        "macdeployqt": ("string", ""),
    },
    "cross": {
        "enabled": ("bool", False),
        "toolchain": ("string", ""),
        "sysroot": ("string", ""),
        "readelf": ("string", "readelf"),
        "lib_dirs": ("list", []),
        "qmake_spec": ("string", ""),
        "arch": ("string", ""),
    },
}


def _read_switch(table, key, default):
    """读取三态开关：TOML 布尔或字符串 ``"auto"``。

    Args:
        table (Reader): 当前配置段。
        key (str): 字段名。
        default: 字段缺失时的默认值。

    Returns:
        bool | str: 布尔值或 ``"auto"``。

    Raises:
        ConfigError: 取值既不是布尔也不是 ``"auto"``。
    """
    if not table.has(key):
        return default
    value = table.data[key]
    if isinstance(value, bool):
        return value
    if value == "auto":
        return "auto"
    raise ConfigError(
        "{0}.{1} must be a boolean or \"auto\"".format(table.where, key))


def _read_auto_false(table, key, default):
    """读取 ``auto``/``false`` 二态开关（不带 true）。

    ``[qt].enabled`` 的 ``auto`` 已表示“检测到 Qt 就部署”，``true`` 没有额外
    语义；允许它只会让 true 与 auto 行为相同，因此这里直接拒绝。

    Args:
        table (Reader): 当前配置段。
        key (str): 字段名。
        default: 字段缺失时的默认值。

    Returns:
        bool | str: ``False`` 或 ``"auto"``。

    Raises:
        ConfigError: 取值不是 ``false`` 或 ``"auto"``。
    """
    if not table.has(key):
        return default
    value = table.data[key]
    if value is False or value == "auto":
        return value
    raise ConfigError(
        "{0}.{1} must be false or \"auto\"".format(table.where, key))


def _read_field(table, key, kind, default):
    """按类型严格读取一个已知键。

    Args:
        table (Reader): 当前配置段。
        key (str): 字段名。
        kind (str): 字段类型（``string``/``bool``/``int``/``list``/
            ``switch``/``auto_false``）。
        default: 字段缺失时的默认值。

    Returns:
        object: 校验后的原生值。

    Raises:
        ConfigError: 类型与配置不符。
    """
    if kind == "bool":
        return table.boolean(key, default)
    if kind == "int":
        return table.integer(key, default, minimum=1)
    if kind == "list":
        return table.string_list(key, default)
    if kind == "switch":
        return _read_switch(table, key, default)
    if kind == "auto_false":
        return _read_auto_false(table, key, default)
    return table.string(key, default)


def _spec(section, key):
    """返回 ``(类型, 默认值)``；未声明的键返回 None。

    Args:
        section (str): 配置段名。
        key (str): 配置项名。

    Returns:
        tuple | None: 字段规格。
    """
    return _SCHEMA.get(section, {}).get(key)


class Config(object):
    """单个 ``cxx_pkg.toml`` 文件的只读视图。

    配置中的路径统一相对 ``[project].root`` 解析；只有 ``root`` 本身
    相对配置文件所在目录解析。

    Args:
        path (str): 配置文件路径。
    """

    def __init__(self, path):
        """加载并解析配置文件。

        Args:
            path (str): 配置文件路径。

        Raises:
            ConfigError: 配置文件不存在、读不出来、TOML 语法有误、存在
                未知段/键，或已知键的类型与 TOML 原生类型不符。
        """
        self._path = os.path.abspath(path)
        self._config_dir = os.path.dirname(self._path)
        raw = load_toml(self._path)
        self._data = self._parse(raw)
        raw_root = self._data["project"]["root"] or "."
        self._root = resolve(self._config_dir, raw_root)
        if not os.path.isdir(self._root):
            raise ConfigError("project.root is not a directory: %s" % self._root)

    def _parse(self, raw):
        """按 schema 严格校验并保存原生值。

        Args:
            raw (dict): TOML 解析结果。

        Returns:
            dict[str, dict]: 段名到字段原生值的映射。

        Raises:
            ConfigError: 未知段/键或字段类型不符。
        """
        root = Reader(raw, "config")
        root.check_keys(_SCHEMA)
        data = {}
        for section, kinds in _SCHEMA.items():
            table = root.table(section)
            table.check_keys(kinds)
            data[section] = {}
            for key, (kind, default) in kinds.items():
                data[section][key] = _read_field(table, key, kind, default)
        return data

    @property
    def root(self):
        """返回项目根目录的绝对路径。

        Returns:
            str: 项目根目录的绝对路径。
        """
        return self._root

    @property
    def config_path(self):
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
        return self.get("project", "version") or "1.0.0"

    def _require(self, section, key, kind):
        """校验访问器与字段类型匹配，避免用错 API 静默读出意外值。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            kind (str): 期望的类型。

        Returns:
            tuple | None: 字段规格；未声明的键返回 None。

        Raises:
            ValueError: 调用方用错访问器。
        """
        spec = _spec(section, key)
        if spec is None:
            return None
        actual = spec[0]
        accepted = kind if isinstance(kind, tuple) else (kind,)
        if actual not in accepted:
            raise ValueError(
                "config {0}.{1} is {2}; use the matching accessor".format(
                    section, key, actual))
        return spec

    def _typed_value(self, section, key, kind):
        """返回已声明类型的字段值；未声明或类型不符时抛 ValueError。

        ``get_bool``/``get_int``/``get_list`` 只差类型名与返回值形态，
        共用这一份类型校验，避免三个访问器各写一遍。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            kind (str): 期望的类型（``bool``/``int``/``list``）。

        Returns:
            object: 字段值；列表返回副本。

        Raises:
            ValueError: 该键未声明或类型不符。
        """
        if self._require(section, key, kind) is None:
            raise ValueError(
                "config {0}.{1} is not a declared {2} key".format(
                    section, key, kind))
        value = self._data[section][key]
        return list(value) if kind == "list" else value

    def get(self, section, key):
        """读取字符串字段（去除首尾空白）。

        布尔/列表字段请用 :meth:`get_bool`/:meth:`get_list`，三态字段请用
        :meth:`get_choice`；用错访问器抛 ``ValueError``（属于编程错误，不是
        配置错误）。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。

        Returns:
            str: 配置值（已声明键总有内置默认值）。

        Raises:
            ValueError: 该键未声明，或不是字符串/三态字段。
        """
        spec = _spec(section, key)
        if spec is None:
            raise ValueError(
                "config {0}.{1} is not a declared key".format(section, key))
        kind = spec[0]
        if kind == "string":
            return self._data[section][key].strip()
        # 三态键也允许按文本读取（调用方需要 "true"/"false"/"auto"）。
        if kind == "switch":
            return self.get_choice(section, key)
        raise ValueError(
            "config {0}.{1} is {2}; use get_bool/get_list".format(
                section, key, kind))

    def get_bool(self, section, key):
        """读取布尔字段。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。

        Returns:
            bool: 配置值（已声明键总有内置默认值）。

        Raises:
            ValueError: 该键未声明或不是布尔字段。
        """
        return self._typed_value(section, key, "bool")

    def get_int(self, section, key):
        """读取整数字段。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。

        Returns:
            int: 配置值（已声明键总有内置默认值）。

        Raises:
            ValueError: 该键未声明或不是整数字段。
        """
        return self._typed_value(section, key, "int")

    def get_list(self, section, key):
        """读取字符串数组字段。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。

        Returns:
            list[str]: 配置值副本或内置默认值副本。

        Raises:
            ValueError: 该键不是列表字段。
        """
        return self._typed_value(section, key, "list")

    def get_choice(self, section, key):
        """读取开关，归一化为 ``true``/``false``/``auto``。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。

        Returns:
            str: 归一化后的开关文本。

        Raises:
            ValueError: 该键不是开关字段。
        """
        if self._require(section, key, ("switch", "auto_false")) is None:
            raise ValueError(
                "config {0}.{1} is not a known switch".format(section, key))
        value = self._data[section][key]
        if isinstance(value, bool):
            return "true" if value else "false"
        return value

    def path(self, section, key, default=""):
        """读取路径配置，并把相对路径解析到项目根目录。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            default (str): 配置项显式空值时使用的默认路径。

        Returns:
            str: 绝对路径；配置项和默认值都为空时返回空字符串。

        Raises:
            ValueError: 该键未声明。
        """
        value = self.get(section, key)
        if not value:
            value = default
        if not value:
            return ""
        return resolve(self.root, value)
