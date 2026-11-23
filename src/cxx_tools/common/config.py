# -*- coding: utf-8 -*-
"""TOML 配置字段读取与类型校验（通用层）。

TOML 文本解析在 :mod:`cxx_tools.common.toml`；这里只负责从已解析的表里取
字段、给默认值，并在类型不符时抛出统一的 ``ConfigError``。ci 与 audit 的配置
解析共用这一套原语（audit 的私有 helper 只是这里的别名，没有第二份实现）；
pkg 的配置是"惰性字符串默认值"模型（读时再转换），与逐字段校验不同，仍留在
:mod:`cxx_tools.pkg.config.reader`。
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


def table_value(data, name):
    """读取表字段并校验类型。

    Args:
        data (dict): 根配置表。
        name (str): 表名。

    Returns:
        dict: 表内容；缺失时返回空表。

    Raises:
        ConfigError: 配置值不是表。
    """
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError('{0} must be a table'.format(name))
    return value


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


def string(data, key, default, where, empty=True):
    """读取可选字符串字段。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        default (str): 字段缺失时的默认值。
        where (str): 错误信息中的配置位置。
        empty (bool): 为 False 时拒绝空字符串（含纯空白）。

    Returns:
        str: 字段值或默认值。

    Raises:
        ConfigError: 字段存在但不是字符串，或不允许为空却为空。
    """
    if key not in data:
        return default
    value = as_string(data[key], '{0}.{1}'.format(where, key))
    if not empty and not value.strip():
        raise ConfigError('{0}.{1} must not be empty'.format(where, key))
    return value


def string_list(data, key, default, where, allow_empty=True,
                reject_blank=False):
    """读取字符串列表字段。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        default (list[str]): 字段缺失时的默认列表。
        where (str): 错误信息中的配置位置。
        allow_empty (bool): 为 False 时拒绝空列表。
        reject_blank (bool): 为 True 时拒绝空字符串元素（audit 的严格口径）。

    Returns:
        list[str]: 字段值或默认值的副本。

    Raises:
        ConfigError: 字段不是字符串列表、含非字符串元素，或不允许空却为空。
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
        if reject_blank and not item.strip():
            raise ConfigError(
                '{0}.{1}[{2}] must not be empty'.format(where, key, index))
        result.append(item)
    if not allow_empty and not result:
        raise ConfigError('{0}.{1} must not be empty'.format(where, key))
    return result


def string_or_list(data, key, default, where, allow_empty=True):
    """读取"字符串或字符串列表"字段。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        default (list[str]): 字段缺失时的默认列表。
        where (str): 错误信息中的配置位置。
        allow_empty (bool): 为 False 时拒绝空列表。

    Returns:
        list[str]: 统一成列表的配置值。

    Raises:
        ConfigError: 值既不是字符串也不是合法的字符串列表。
    """
    if key not in data:
        return list(default)
    value = data[key]
    if isinstance(value, str):
        if not value.strip():
            raise ConfigError('{0}.{1} must not be empty'.format(where, key))
        return [value]
    return string_list(data, key, default, where, allow_empty=allow_empty)


def boolean(data, key, default, where):
    """读取布尔字段。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        default (bool): 字段缺失时的默认值。
        where (str): 错误信息中的配置位置。

    Returns:
        bool: 字段值或默认值。

    Raises:
        ConfigError: 值不是布尔。
    """
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError('{0}.{1} must be a boolean'.format(where, key))
    return value


def integer_or_none(data, key, where, minimum=None):
    """读取可缺省的整数字段。

    None 表示"这一项没配"；不用 0 当哨兵，因为 0 本身可能是合法配置。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        where (str): 错误信息中的配置位置。
        minimum (int | None): 允许的最小值；None 表示不校验。

    Returns:
        int | None: 字段值；未配置时为 None。

    Raises:
        ConfigError: 值不是整数或小于最小值。
    """
    if key not in data:
        return None
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError('{0}.{1} must be an integer'.format(where, key))
    if minimum is not None and value < minimum:
        raise ConfigError('{0}.{1} must be >= {2}'.format(where, key, minimum))
    return value


def integer(data, key, default, where, minimum=None):
    """读取整数字段并校验范围。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        default (int): 字段缺失时的默认值。
        where (str): 错误信息中的配置位置。
        minimum (int | None): 允许的最小值；None 表示不校验。

    Returns:
        int: 字段值或默认值。

    Raises:
        ConfigError: 值不是整数或小于最小值。
    """
    if key not in data:
        return default
    return integer_or_none(data, key, where, minimum=minimum)


def string_map(data, key, where):
    """读取字符串到字符串的表。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        where (str): 错误信息中的配置位置。

    Returns:
        dict[str, str]: 映射内容。

    Raises:
        ConfigError: 结构或元素类型不合法。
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


def string_list_map(data, key, where):
    """读取字符串到字符串列表的表。

    Args:
        data (dict): 当前 TOML 表。
        key (str): 字段名。
        where (str): 错误信息中的配置位置。

    Returns:
        dict[str, list[str]]: 映射内容。

    Raises:
        ConfigError: 结构或元素类型不合法。
    """
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError('{0}.{1} must be a table'.format(where, key))
    result = {}
    for name, items in value.items():
        if not isinstance(name, str) or not isinstance(items, list):
            raise ConfigError(
                '{0}.{1} must map target names to argument lists'.format(where, key))
        args = []
        for index, item in enumerate(items):
            if not isinstance(item, str):
                raise ConfigError(
                    '{0}.{1}.{2}[{3}] must be a string'.format(
                        where, key, name, index))
            args.append(item)
        result[name] = args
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
