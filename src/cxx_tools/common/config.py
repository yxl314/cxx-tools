# -*- coding: utf-8 -*-
"""统一配置读取层：``load_toml`` 加带上下文的 ``Reader``。

四个工具的配置读取都收敛到这一处：

- :func:`load_toml` 是唯一的"读文件 + TOML 解析"入口；文件不存在、读不出来
  或 TOML 语法错误都转成 :class:`ConfigError`，文案统一。
- :class:`Reader` 是带位置的配置表视图；``table``/``check_keys``/``required``
  与各字段读取方法都以 ``where.key`` 的形式报错，调用方不再自己拼错误信息。
- 字段口径统一（详见根 README 的"配置约定"）：列表字段只接受 TOML 数组；
  布尔/整数只接受 TOML 原生类型；未知键一律报错；列表元素不允许空字符串。
  唯一保留"字符串或数组"两种写法的是值本身可以是单个命令的字段（如
  ``clang_tidy``、``command``）：字符串等价于单元素列表。
"""

from __future__ import annotations

import os

from .errors import ConfigError
from .toml import TomlError, load_file


def load_toml(path):
    """读取并解析 UTF-8 TOML 配置文件，错误统一为 :class:`ConfigError`。

    文件不存在、无法读取、非 UTF-8 或 TOML 语法错误都在这里收敛；相对
    路径按当前进程工作目录解析（调用方通常先自己 ``abspath`` 再传入）。

    Args:
        path (str | os.PathLike): 配置文件路径。

    Returns:
        dict: 解析后的根表。

    Raises:
        ConfigError: 文件不存在、读不出来或 TOML 非法。
    """
    absolute = os.path.abspath(path)
    if not os.path.isfile(absolute):
        raise ConfigError("config file not found: {0}".format(absolute))
    try:
        return load_file(absolute)
    except TomlError as exc:
        raise ConfigError("invalid TOML in {0}: {1}".format(absolute, exc))
    except OSError as exc:
        raise ConfigError("cannot read config {0}: {1}".format(absolute, exc))


class Reader(object):
    """带位置的 TOML 表读取器。

    ``where`` 是这张表在配置里的位置（根表为 ``config``，子表为
    ``config.<name>``），所有错误都带上它。``data`` 是底层 dict，仅供
    需要自定义遍历的调用方（例如检查组表）使用，字段读取仍应走方法。

    Args:
        data (dict): 当前 TOML 表。
        where (str): 错误信息里的配置位置。
    """

    def __init__(self, data, where):
        """初始化。

        Args:
            data (dict): 当前 TOML 表。
            where (str): 错误信息里的配置位置。
        """
        self.data = data
        self.where = where

    def _label(self, key):
        """返回字段在错误信息里的完整位置。

        Args:
            key (str): 字段名。

        Returns:
            str: ``where.key``；根表位置为空时只返回 ``key``。
        """
        if self.where:
            return "{0}.{1}".format(self.where, key)
        return key

    def _checked_default(self, key, default, allow_empty):
        """返回默认列表，并在字段必填时拒绝空默认值。

        Args:
            key (str): 字段名。
            default (Iterable[str]): 默认列表。
            allow_empty (bool): 是否允许空列表。

        Returns:
            list[str]: 默认值副本。

        Raises:
            ConfigError: 必填字段的默认值为空。
        """
        result = list(default)
        if not allow_empty and not result:
            raise ConfigError(
                "{0} must not be empty".format(self._label(key)))
        return result

    def has(self, key):
        """判断字段是否显式配置。

        Args:
            key (str): 字段名。

        Returns:
            bool: 配置中是否存在该键。
        """
        return key in self.data

    def check_keys(self, allowed):
        """检查表内是否只有允许的键。

        Args:
            allowed (Iterable[str]): 允许的键集合。

        Raises:
            ConfigError: 存在未知键。
        """
        allowed = frozenset(allowed)
        for key in self.data:
            if key not in allowed:
                raise ConfigError("unknown key {0!r} in {1}".format(
                    key, self.where or "config"))

    def table(self, key, required=False):
        """读取子表，返回带位置的 Reader。

        缺省表返回空表视图：可选配置段未配置时，各字段取默认值。字段存在
        但不是表时抛错。

        Args:
            key (str): 表名。
            required (bool): 为 True 时要求该表存在。

        Returns:
            Reader: 子表读取器。

        Raises:
            ConfigError: 键缺失但要求存在，或值不是表。
        """
        label = self._label(key)
        if key not in self.data:
            if required:
                raise ConfigError("{0} is required".format(label))
            return Reader({}, label)
        value = self.data[key]
        if not isinstance(value, dict):
            raise ConfigError("{0} must be a table".format(label))
        return Reader(value, label)

    def required(self, key):
        """读取必填字段的原始值。

        Args:
            key (str): 字段名。

        Returns:
            object: 字段原始值。

        Raises:
            ConfigError: 字段缺失。
        """
        if key not in self.data:
            raise ConfigError("{0} is required".format(self._label(key)))
        return self.data[key]

    def string(self, key, default, empty=True):
        """读取字符串字段。

        Args:
            key (str): 字段名。
            default (str): 字段缺失时的默认值。
            empty (bool): 为 False 时拒绝空字符串（含纯空白）。

        Returns:
            str: 字段值或默认值。

        Raises:
            ConfigError: 值不是字符串，或不允许为空却为空。
        """
        if key not in self.data:
            return default
        label = self._label(key)
        value = self.data[key]
        if not isinstance(value, str):
            raise ConfigError("{0} must be a string".format(label))
        if not empty and not value.strip():
            raise ConfigError("{0} must not be empty".format(label))
        return value

    def string_list(self, key, default=(), allow_empty=True):
        """读取字符串列表字段。

        列表只接受 TOML 数组；元素必须是非空字符串。

        Args:
            key (str): 字段名。
            default (Iterable[str]): 字段缺失时的默认列表。
            allow_empty (bool): 为 False 时拒绝空列表。

        Returns:
            list[str]: 字段值或默认值的副本。

        Raises:
            ConfigError: 不是字符串数组、含非字符串/空元素，或不允许空却为空。
        """
        if key not in self.data:
            return self._checked_default(key, default, allow_empty)
        label = self._label(key)
        value = self.data[key]
        if not isinstance(value, list):
            raise ConfigError(
                "{0} must be a list of strings".format(label))
        result = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise ConfigError(
                    "{0}[{1}] must be a string".format(label, index))
            if not item.strip():
                raise ConfigError(
                    "{0}[{1}] must not be empty".format(label, index))
            result.append(item)
        if not allow_empty and not result:
            raise ConfigError("{0} must not be empty".format(label))
        return result

    def string_or_list(self, key, default=(), allow_empty=True):
        """读取"单个字符串或字符串数组"字段。

        用于值本身可以是单个命令的字段（``clang_tidy``、``command`` 等）：
        字符串等价于单元素列表，数组表示候选/参数序列。这是统一约定里
        唯一允许字符串形式的列表口径。

        Args:
            key (str): 字段名。
            default (Iterable[str]): 字段缺失时的默认列表。
            allow_empty (bool): 为 False 时拒绝空列表。

        Returns:
            list[str]: 字段值或默认值的副本。

        Raises:
            ConfigError: 类型非法、元素不是非空字符串，或不允许空却为空。
        """
        if key not in self.data:
            return self._checked_default(key, default, allow_empty)
        label = self._label(key)
        value = self.data[key]
        if isinstance(value, str):
            if not value.strip():
                raise ConfigError("{0} must not be empty".format(label))
            return [value]
        if not isinstance(value, list):
            raise ConfigError(
                "{0} must be a string or a list of strings".format(label))
        result = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise ConfigError(
                    "{0}[{1}] must be a string".format(label, index))
            if not item.strip():
                raise ConfigError(
                    "{0}[{1}] must not be empty".format(label, index))
            result.append(item)
        if not allow_empty and not result:
            raise ConfigError("{0} must not be empty".format(label))
        return result

    def boolean(self, key, default):
        """读取布尔字段；只接受 TOML 布尔值。

        Args:
            key (str): 字段名。
            default (bool): 字段缺失时的默认值。

        Returns:
            bool: 字段值或默认值。

        Raises:
            ConfigError: 值不是布尔。
        """
        if key not in self.data:
            return default
        value = self.data[key]
        if not isinstance(value, bool):
            raise ConfigError(
                "{0} must be a boolean".format(self._label(key)))
        return value

    def integer(self, key, default, minimum=None):
        """读取整数字段；只接受 TOML 整数。

        Args:
            key (str): 字段名。
            default (int): 字段缺失时的默认值。
            minimum (int | None): 允许的最小值；None 表示不校验。

        Returns:
            int: 字段值或默认值。

        Raises:
            ConfigError: 值不是整数或小于最小值。
        """
        if key not in self.data:
            return default
        value = self.data[key]
        label = self._label(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError("{0} must be an integer".format(label))
        if minimum is not None and value < minimum:
            raise ConfigError("{0} must be >= {1}".format(label, minimum))
        return value

    def integer_or_none(self, key, minimum=None):
        """读取可缺省的整数字段；None 表示"没配"。

        Args:
            key (str): 字段名。
            minimum (int | None): 允许的最小值；None 表示不校验。

        Returns:
            int | None: 字段值；未配置时为 None。

        Raises:
            ConfigError: 值不是整数或小于最小值。
        """
        if key not in self.data:
            return None
        value = self.data[key]
        label = self._label(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError("{0} must be an integer".format(label))
        if minimum is not None and value < minimum:
            raise ConfigError("{0} must be >= {1}".format(label, minimum))
        return value

    def string_map(self, key):
        """读取字符串到字符串的表。

        Args:
            key (str): 字段名。

        Returns:
            dict[str, str]: 映射内容；未配置时为空表。

        Raises:
            ConfigError: 不是表或元素不是字符串。
        """
        if key not in self.data:
            return {}
        label = self._label(key)
        value = self.data[key]
        if not isinstance(value, dict):
            raise ConfigError(
                "{0} must be a table of strings".format(label))
        result = {}
        for name, item in value.items():
            if not isinstance(name, str) or not isinstance(item, str):
                raise ConfigError(
                    "{0} must map strings to strings".format(label))
            result[name] = item
        return result

    def string_list_map(self, key):
        """读取字符串到字符串列表的表。

        Args:
            key (str): 字段名。

        Returns:
            dict[str, list[str]]: 映射内容；未配置时为空表。

        Raises:
            ConfigError: 不是表，或值不是字符串数组。
        """
        if key not in self.data:
            return {}
        label = self._label(key)
        value = self.data[key]
        if not isinstance(value, dict):
            raise ConfigError("{0} must be a table".format(label))
        result = {}
        for name, items in value.items():
            if not isinstance(name, str) or not isinstance(items, list):
                raise ConfigError(
                    "{0} must map names to argument lists".format(label))
            args = []
            for index, item in enumerate(items):
                if not isinstance(item, str):
                    raise ConfigError(
                        "{0}.{1}[{2}] must be a string".format(
                            label, name, index))
                args.append(item)
            result[name] = args
        return result

    def command(self, key, default=None):
        """读取单个命令：非空字符串，或非空字符串数组（argv）。

        Args:
            key (str): 字段名。
            default: 字段缺失时的默认值；默认 ``None`` 表示必填。

        Returns:
            str | list[str]: 可执行命令。

        Raises:
            ConfigError: 字段缺失且无默认值、命令为空或元素类型非法。
        """
        if key not in self.data:
            if default is None:
                return self.required(key)
            return default
        return _command_value(self.data[key], self._label(key))

    def commands(self, key):
        """读取命令列表：每项是 shell 字符串或 argv 数组。

        Args:
            key (str): 字段名。

        Returns:
            list: 命令列表；未配置时为空列表。

        Raises:
            ConfigError: 命令列表结构或元素类型非法。
        """
        if key not in self.data:
            return []
        return _command_values(self.data[key], self._label(key))


def _command_value(value, where):
    """校验单个命令值。

    命令不是"列表字段"：字符串表示交给 shell 的整条命令，数组表示直接
    执行的 argv；两种形式都必须是字符串且非空。

    Args:
        value (object): 字符串命令或 argv 数组。
        where (str): 错误信息里的配置位置。

    Returns:
        str | list[str]: 可执行命令。

    Raises:
        ConfigError: 命令为空或元素类型非法。
    """
    if isinstance(value, str):
        if not value.strip():
            raise ConfigError("{0} must not be empty".format(where))
        return value
    if isinstance(value, list):
        if not value:
            raise ConfigError("{0} must not be empty".format(where))
        argv = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise ConfigError(
                    "{0}[{1}] must be a string".format(where, index))
            argv.append(item)
        return argv
    raise ConfigError(
        "{0} must be a string or a list of strings".format(where))


def _command_values(value, where):
    """校验命令列表。

    Args:
        value (object): 命令列表配置值。
        where (str): 错误信息里的配置位置。

    Returns:
        list: 字符串命令或 argv 数组组成的命令列表。

    Raises:
        ConfigError: 列表结构或元素类型非法。
    """
    if not isinstance(value, list):
        raise ConfigError("{0} must be a list".format(where))
    result = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            if not item.strip():
                raise ConfigError(
                    "{0}[{1}] must not be empty".format(where, index))
            result.append(item)
        elif isinstance(item, list):
            result.append(_command_value(item, "{0}[{1}]".format(where, index)))
        else:
            raise ConfigError(
                "{0}[{1}] must be a string or a list of strings".format(
                    where, index))
    return result


def reject_jobs_args(values, where):
    """拒绝 build_args 中的 -jN，并行度只能来自 --jobs。

    Args:
        values (list[str]): 待检查的构建参数。
        where (str): 错误信息里的配置位置。

    Raises:
        ConfigError: 参数中出现 ``-jN``。
    """
    for item in values:
        if item.startswith("-j") and item[2:].isdigit():
            raise ConfigError(
                "remove -jN from {0}; use --jobs N".format(where))
