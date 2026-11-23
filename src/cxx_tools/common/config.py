# -*- coding: utf-8 -*-
"""TOML 配置字段读取与类型校验（通用层）。

TOML 文本解析在 :mod:`cxx_tools.common.toml`；这里只负责从已解析的表里
取字段、给默认值，并在类型不符时抛出统一的 ``ConfigError``。目前 ci 已
接入；audit / standardize / pkg 仍有各自的字段读取逻辑（错误类型不同），
后续按需迁移。
"""

from .errors import ConfigError


def check_keys(data, allowed, where):
    """检查 TOML 表是否包含未知键。

    Args:
        data (dict): 待检查的 TOML 表。
        allowed (frozenset): 允许的键集合。
        where (str): 错误信息中的配置位置。

    Raises:
        ConfigError: 存在未知键。
    """
    for key in data:
        if key not in allowed:
            raise ConfigError('unknown key {0!r} in {1}'.format(key, where))


def as_string(value, where):
    """检查并返回字符串配置值。

    Args:
        value (object): 待检查的配置值。
        where (str): 错误信息中的配置位置。

    Returns:
        str: 原字符串值。

    Raises:
        ConfigError: 值不是字符串。
    """
    if not isinstance(value, str):
        raise ConfigError('{0} must be a string'.format(where))
    return value


def string(data, key, default, where):
    """读取可选字符串字段。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        default (str): 字段缺失时的默认值。
        where (str): 错误信息中的配置位置。

    Returns:
        str: 字段值或默认值。

    Raises:
        ConfigError: 字段存在但不是字符串。
    """
    if key not in data:
        return default
    return as_string(data[key], '{0}.{1}'.format(where, key))


def string_list(data, key, default, where):
    """读取字符串列表字段。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        default (list[str]): 字段缺失时的默认列表。
        where (str): 错误信息中的配置位置。

    Returns:
        list[str]: 字段值或默认值的副本。

    Raises:
        ConfigError: 字段不是字符串列表或含非字符串元素。
    """
    if key not in data:
        return list(default)
    value = data[key]
    if not isinstance(value, list):
        raise ConfigError('{0}.{1} must be a list of strings'.format(where, key))
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ConfigError('{0}.{1}[{2}] must be a string'.format(where, key, index))
        result.append(item)
    return result


def env_map(data, key, where):
    """读取环境变量表。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        where (str): 错误信息中的配置位置。

    Returns:
        dict[str, str]: 环境变量映射。

    Raises:
        ConfigError: 字段不是字符串到字符串的表。
    """
    if key not in data:
        return {}
    value = data[key]
    if not isinstance(value, dict):
        raise ConfigError('{0}.{1} must be a table of strings'.format(where, key))
    result = {}
    for name, item in value.items():
        if not isinstance(name, str) or not isinstance(item, str):
            raise ConfigError('{0}.{1} must map strings to strings'.format(where, key))
        result[name] = item
    return result


def _command_values(value, where):
    """解析命令列表。

    Args:
        value (object): 命令列表配置值。
        where (str): 错误信息中的配置位置。

    Returns:
        list: 字符串命令或 argv 列表组成的命令列表。

    Raises:
        ConfigError: 列表结构或元素类型非法。
    """
    if not isinstance(value, list):
        raise ConfigError('{0} must be a list'.format(where))
    result = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            if not item.strip():
                raise ConfigError('{0}[{1}] must not be empty'.format(where, index))
            result.append(item)
        elif isinstance(item, list):
            argv = command_value(
                item, '{0}[{1}]'.format(where, index))
            result.append(argv)
        else:
            raise ConfigError(
                '{0}[{1}] must be a string or a list of strings'.format(where, index))
    return result


def command_value(value, where):
    """解析单个命令。

    Args:
        value (object): 字符串命令或 argv 列表。
        where (str): 错误信息中的配置位置。

    Returns:
        str | list[str]: 可执行命令。

    Raises:
        ConfigError: 命令为空或元素类型非法。
    """
    if isinstance(value, str):
        if not value.strip():
            raise ConfigError('{0} must not be empty'.format(where))
        return value
    if isinstance(value, list):
        if not value:
            raise ConfigError('{0} must not be empty'.format(where))
        argv = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise ConfigError('{0}[{1}] must be a string'.format(where, index))
            argv.append(item)
        return argv
    raise ConfigError('{0} must be a string or a list of strings'.format(where))


def commands(data, where):
    """读取 custom 测试命令列表。

    Args:
        data (dict): 当前 TOML 表。
        where (str): 错误信息中的配置位置。

    Returns:
        list: 命令列表；未配置时为空列表。

    Raises:
        ConfigError: 命令列表结构或元素类型非法。
    """
    if "commands" not in data:
        return []
    return _command_values(data["commands"], '{0}.commands'.format(where))


def reject_jobs_args(values, where):
    """拒绝 build_args 中的 -jN，并行度只能来自 --jobs。

    Args:
        values (list[str]): 待检查的构建参数。
        where (str): 错误信息中的配置位置。

    Raises:
        ConfigError: 参数中出现 ``-jN``。
    """
    for item in values:
        if item.startswith("-j") and item[2:].isdigit():
            raise ConfigError(
                "remove -jN from {0}; use --jobs N".format(where))
