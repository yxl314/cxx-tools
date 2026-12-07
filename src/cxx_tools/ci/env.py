# -*- coding: utf-8 -*-
"""流水线注入环境变量的读写（Windows 大小写不敏感）。

``[env]`` 合并由 :func:`cxx_tools.common.host.merge_env` 负责；但合并之后
流水线还会注入 ``JOBS``、``QT_QPA_PLATFORM``、``CXX_CI_*`` 等保留变量。
Windows 的环境变量名大小写不敏感，直接 ``env["JOBS"] = ...`` 会新增一个仅
大小写不同的键，子进程实际拿到哪个由系统决定。本模块把这类注入统一成
"先按大小写不敏感找已有键、复用键名"，与 ``merge_env`` 的语义保持一致。
"""

from ..common import host
from ..common.errors import ConfigError


def get_env(env, key, default=None):
    """读取环境变量；Windows 上按大小写不敏感匹配键名。

    Args:
        env (dict): 环境变量表。
        key (str): 变量名。
        default: 键不存在时的返回值。

    Returns:
        变量值；不存在时返回 ``default``。
    """
    if not host.is_windows():
        return env.get(key, default)
    folded = key.casefold()
    for name, value in env.items():
        if name.casefold() == folded:
            return value
    return default


def set_env(env, key, value):
    """写入环境变量；Windows 上复用已存在的同名键（保留原键名）。

    Args:
        env (dict): 环境变量表（原地修改）。
        key (str): 变量名。
        value (str): 变量值。

    Returns:
        dict: 修改后的 ``env``，便于链式调用。
    """
    if host.is_windows():
        folded = key.casefold()
        for name in env:
            if name.casefold() == folded:
                env[name] = value
                return env
    env[key] = value
    return env


def validate_env_map(env, where="env"):
    """校验 ``[env]`` 的变量名/值，非法时抛配置错误。

    Python 的 ``subprocess`` 只接受"非空、不含 ``=``、不含 NUL"的变量名与
    不含 NUL 的值；非法配置此前要到 configure 阶段才暴露成
    ``cannot execute: ... illegal environment variable name``（退出码 127，
    被当成构建失败），用户会去排查工具链而不是配置（CI3-9）。这里在配置
    加载期按同一口径校验，与真实的退出码 2 对齐。

    变量名不强制 ``^[A-Za-z_][A-Za-z0-9_]*$``：POSIX 下空格等字符是合法的
    （``A B=x`` 能正常传给子进程），跨平台仅禁止两边都会失败的字符。

    Args:
        env (dict[str, str]): 已解析的 ``[env]`` 表。
        where (str): 错误信息里的配置位置，例如 ``env``。

    Raises:
        ConfigError: 变量名为空、含 ``=`` 或 NUL，或值含 NUL。
    """
    for name, value in (env or {}).items():
        label = "{0}.{1!r}".format(where, name)
        if not name:
            raise ConfigError(
                "{0}: environment variable name must not be empty".format(
                    where))
        if "=" in name:
            raise ConfigError(
                "{0} is not a valid environment variable name: names must "
                "not contain '='".format(label))
        if "\x00" in name or "\x00" in value:
            raise ConfigError(
                "{0} must not contain NUL characters".format(label))
