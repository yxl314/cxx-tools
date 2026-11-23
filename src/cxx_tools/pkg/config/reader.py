# -*- coding: utf-8 -*-
"""cxx_tools.pkg 的 TOML 配置读取模块。

仅导出 :class:`Config`。配置文件的读取、字段位置与类型校验统一由
:mod:`cxx_tools.common.config` 提供：

- ``load_toml`` 负责读文件，文件缺失/读不出来/TOML 非法都报 ``ConfigError``；
- 已知键在加载期按 TOML 原生类型严格校验：布尔键只接受 ``true``/``false``，
  列表键只接受字符串数组，整数键只接受整数；不再把 ``"true"``、``"1,2"``
  这类字符串当合法值；
- 未知配置段/键一律报 ``ConfigError``；
- 两个三态键（``[build].install``、``[qt].enabled``）接受 TOML 布尔或
  字符串 ``"auto"``，通过 :meth:`Config.get_choice` 读取；
- 同目录的公共配置 ``cxx_tools.toml`` 会补齐 ``[build]`` 段未显式配置的
  ``build_dir``/``cmake``/``qmake``/``make``/``cmake_args``/``make_args``；
  工具配置显式键优先，公共配置不存在时行为不变。

加载后仍是惰性字符串视图：调用方按需用 ``get``/``get_bool``/``get_list``/
``get_choice``/``path_value`` 取值。显式空字符串按"未设置"处理（回退默认），
显式空数组表示真正的空列表。
"""

import os
import shlex

from ...common import host
from ...common.config import Reader, load_common_config, load_toml
from ...common.errors import ConfigError

__all__ = ["Config"]


# 每个配置段的键 → (类型, 默认值)。类型决定加载期的严格校验与访问器口径：
#   string  标量字符串
#   bool    TOML 布尔
#   list    字符串数组
#   switch  TOML 布尔或字符串 "auto"（三态开关）
_SCHEMA = {
    "project": {
        "name": ("string", ""),
        "version": ("string", "1.0.0"),
    },
    "build": {
        "system": ("string", "auto"),
        "source": ("string", "."),
        "build_dir": ("string", "build"),
        "target": ("string", ""),
        "project_file": ("string", ""),
        "binary": ("string", ""),
        "qmake": ("string", ""),
        "make": ("string", "make"),
        "cmake": ("string", "cmake"),
        "cmake_args": ("string", ""),
        "make_args": ("string", "-j4"),
        "lib_dirs": ("list", []),
        "no_build": ("bool", False),
        # 安装阶段开关：true（默认，保持既有行为）/false（跳过 install，
        # 直接收构建产物）/auto（构建后探测构建系统是否真的有 install 目标）。
        "install": ("switch", True),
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
        # rpm spec 的 License 字段；默认保持既有的 Proprietary。其他格式
        # 目前不写许可证元数据，这个键只影响 rpm。
        "license": ("string", "Proprietary"),
        "files": ("list", []),
        "dirs": ("list", []),
        "lib_dirs": ("list", []),
        "checksums": ("bool", True),
        "max_glibc": ("string", ""),
    },
    "qt": {
        "enabled": ("switch", "auto"),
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


def _read_field(table, key, kind, default):
    """按类型严格读取一个已知键。

    Args:
        table (Reader): 当前配置段。
        key (str): 字段名。
        kind (str): 字段类型（``string``/``bool``/``list``/``switch``）。
        default: 字段缺失时的默认值。

    Returns:
        object: 校验后的原生值。

    Raises:
        ConfigError: 类型与配置不符。
    """
    if kind == "bool":
        return table.boolean(key, default)
    if kind == "list":
        return table.string_list(key, default)
    if kind == "switch":
        return _read_switch(table, key, default)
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


#: 公共配置键 → ``[build]`` 段对应键。只在该键没有被工具配置显式写出时
#: 生效；``cmake_args``/``make_args`` 在公共配置里是数组，写入时渲染成本
#: 工具"参数文本"的口径，保证下游 split_args 还原出同样的参数。
_COMMON_BUILD_FALLBACK = {
    "build_dir": "build_dir",
    "cmake": "cmake",
    "qmake": "qmake",
    "make": "make",
    "cmake_args": "cmake_args",
    "make_args": "make_args",
}


def _quote_windows_arg(value):
    """按 Windows 命令行规则给单个参数加引号。

    与 :func:`cxx_tools.common.process._split_windows_args` 配套：含空白或
    双引号的 token 用双引号包裹，内部双引号转义；末尾反斜杠成对翻倍，避免
    收尾引号被当成转义。

    Args:
        value (str): 参数 token。

    Returns:
        str: 可被 ``split_args`` 还原的参数文本片段。
    """
    if value and not any(char.isspace() for char in value) and '"' not in value:
        return value
    escaped = value.replace('"', '\\"')
    trailing = len(escaped) - len(escaped.rstrip("\\"))
    if trailing:
        escaped = escaped[:-trailing] + "\\" * (trailing * 2)
    return '"{0}"'.format(escaped)


def _args_text(values):
    """把公共配置的参数数组渲染成 ``[build]`` 的参数文本。

    cxx-pkg 的参数键是"按平台引号规则拆分的文本"，公共配置统一是数组；
    这里做序列化，使下游 ``split_args`` 得到的参数与公共配置一致。POSIX 上
    用 shell 引号规则（可无损还原），Windows 上用双引号包裹含空白的 token。

    Args:
        values (list[str]): 公共配置里已校验的参数数组。

    Returns:
        str: 参数文本。
    """
    if host.is_windows():
        return " ".join(_quote_windows_arg(value) for value in values)
    return " ".join(shlex.quote(value) for value in values)


class Config(object):
    """单个 ``cxx_pkg.toml`` 文件的只读视图。

    相对于配置文件所在目录的路径由 :meth:`path_value` 解析。

    Args:
        path (str): 配置文件路径。
    """

    def __init__(self, path):
        """加载并解析配置文件。

        同目录若存在 ``cxx_tools.toml``，其 ``build_dir``/``cmake``/``qmake``/
        ``make``/``cmake_args``/``make_args`` 会补齐 ``[build]`` 段未显式
        配置的键；公共配置不存在时行为与没有这套机制时一致。

        Args:
            path (str): 配置文件路径。

        Raises:
            ConfigError: 配置文件不存在、读不出来、TOML 语法有误、存在
                未知段/键，或已知键的类型与 TOML 原生类型不符；同目录公共
                配置非法时同样报配置错误。
        """
        self._path = os.path.abspath(path)
        self.base_dir = os.path.dirname(self._path)
        raw = load_toml(self._path)
        self._data, self._explicit = self._parse(raw)
        self._common = load_common_config(self._path)
        self._apply_common_defaults()

    def _apply_common_defaults(self):
        """用公共配置补齐 ``[build]`` 段未显式配置的键。

        显式配置（包括显式空值）优先，公共配置只补缺省。
        """
        for key, common_key in _COMMON_BUILD_FALLBACK.items():
            if (("build", key) in self._explicit
                    or not self._common.has(common_key)):
                continue
            value = self._common.get(common_key)
            if common_key in ("cmake_args", "make_args"):
                value = _args_text(value)
            self._data["build"][key] = value

    def _parse(self, raw):
        """按 schema 严格校验并保存原生值。

        Args:
            raw (dict): TOML 解析结果。

        Returns:
            tuple[dict, set]: 段名到字段原生值的映射，以及显式写出的
                ``(段名, 键名)`` 集合（公共配置默认值只在缺失时补位）。

        Raises:
            ConfigError: 未知段/键或字段类型不符。
        """
        root = Reader(raw, "config")
        root.check_keys(_SCHEMA)
        data = {}
        explicit = set()
        for section, kinds in _SCHEMA.items():
            table = root.table(section)
            table.check_keys(kinds)
            data[section] = {}
            for key, (kind, default) in kinds.items():
                data[section][key] = _read_field(table, key, kind, default)
                if table.has(key):
                    explicit.add((section, key))
        return data, explicit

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
        if actual != kind:
            raise ValueError(
                "config {0}.{1} is {2}; use the matching accessor".format(
                    section, key, actual))
        return spec

    def get(self, section, key, default=None):
        """读取字符串字段（去除首尾空白）。

        布尔/列表字段请用 :meth:`get_bool`/:meth:`get_list`，三态字段请用
        :meth:`get_choice`；用错访问器抛 ``ValueError``（属于编程错误，不是
        配置错误）。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            default (str): 可选的显式默认值；省略时使用内置默认值。

        Returns:
            str: 配置值、显式默认值或内置默认值。

        Raises:
            ValueError: 该键不是字符串/三态字段。
        """
        spec = _spec(section, key)
        if spec is not None:
            kind = spec[0]
            if kind == "string":
                return self._data[section][key].strip()
            # 三态键也允许按文本读取（调用方需要 "true"/"false"/"auto"）。
            if kind == "switch":
                return self.get_choice(section, key)
            raise ValueError(
                "config {0}.{1} is {2}; use get_bool/get_list".format(
                    section, key, kind))
        if default is not None:
            return default
        return ""

    def get_bool(self, section, key, default=False):
        """读取布尔字段。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。
            default (bool): 配置项缺失且没有内置默认值时的布尔值。

        Returns:
            bool: 配置值或内置默认值。

        Raises:
            ValueError: 该键不是布尔字段。
        """
        spec = self._require(section, key, "bool")
        if spec is None:
            return bool(default)
        return self._data[section][key]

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
        spec = self._require(section, key, "list")
        if spec is None:
            return []
        return list(self._data[section][key])

    def get_choice(self, section, key):
        """读取三态开关，归一化为 ``true``/``false``/``auto``。

        Args:
            section (str): 配置段名。
            key (str): 配置项名。

        Returns:
            str: 归一化后的开关文本。

        Raises:
            ValueError: 该键不是三态开关。
        """
        if self._require(section, key, "switch") is None:
            raise ValueError(
                "config {0}.{1} is not a known switch".format(section, key))
        value = self._data[section][key]
        if isinstance(value, bool):
            return "true" if value else "false"
        return value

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
