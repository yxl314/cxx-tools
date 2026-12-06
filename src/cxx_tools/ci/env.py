# -*- coding: utf-8 -*-
"""流水线注入环境变量的读写（Windows 大小写不敏感）。

``[env]`` 合并由 :func:`cxx_tools.common.host.merge_env` 负责；但合并之后
流水线还会注入 ``JOBS``、``QT_QPA_PLATFORM``、``CXX_CI_*`` 等保留变量。
Windows 的环境变量名大小写不敏感，直接 ``env["JOBS"] = ...`` 会新增一个仅
大小写不同的键，子进程实际拿到哪个由系统决定。本模块把这类注入统一成
"先按大小写不敏感找已有键、复用键名"，与 ``merge_env`` 的语义保持一致。
"""

from ..common import host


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
