# -*- coding: utf-8 -*-
"""CI 前置门禁：按配置顺序执行项目提供的脚本。"""

import os

from ..common.config import Reader
from ..common.errors import ConfigError
from .command import run_script_command
from .constants import GATE_KEYS, SCRIPT_TIMEOUT_DEFAULT
from .env import get_env, set_env


def parse_gate(data):
    """解析 ``[gate]``。

    门禁命令只接受 argv 数组：不经过 shell，才能直接复用
    :func:`cxx_tools.common.process.run_script` 的超时与进程树清理。

    Args:
        data (dict): 根配置表。

    Returns:
        dict | None: ``{"commands": list[list[str]], "timeout_sec": int}``；
        未配置时为 None。

    Raises:
        ConfigError: 表结构、命令列表或超时非法。
    """
    root_reader = Reader(data, "config")
    if not root_reader.has("gate"):
        return None
    value = root_reader.table("gate")
    value.check_keys(GATE_KEYS)
    if not value.has("commands"):
        raise ConfigError("gate.commands is required")
    commands = value.commands("commands")
    if not commands:
        raise ConfigError("gate.commands must not be empty")
    for index, command in enumerate(commands):
        if isinstance(command, str):
            raise ConfigError(
                "gate.commands[{0}] must be an argv list".format(index))
    return {
        "commands": commands,
        "timeout_sec": value.integer(
            "timeout_sec", SCRIPT_TIMEOUT_DEFAULT, minimum=1),
    }


def run_gate(cfg, base_env):
    """执行全部门禁命令；任一失败时不允许进入流水线。

    所有门禁命令都会执行完再汇总，便于一次看到多个门禁问题；任一命令
    失败返回 False，调用方不得再执行 clean/configure/build/test。

    Args:
        cfg (dict): 完整配置。
        base_env (dict): 已合并项目环境变量的基础环境。

    Returns:
        bool: 未配置门禁或全部门禁通过返回 True；任一失败返回 False。
    """
    gate = cfg.get("gate")
    if gate is None:
        return True
    commands = gate["commands"]
    total = len(commands)
    failed = 0
    log_dir = os.path.join(cfg["output"]["dir"], "gate")
    for index, command in enumerate(commands, 1):
        env = dict(base_env)
        # Windows 上环境变量名大小写不敏感：用户可能已用大小写变体写了
        # CXX_CI_*，注入必须复用已有键名而不是产生重复键。
        set_env(env, "CXX_CI_ROOT", cfg["root"])
        set_env(env, "CXX_CI_BUILD_DIR", cfg["build"])
        set_env(env, "CXX_CI_LOG_DIR", cfg["output"]["dir"])
        set_env(env, "CXX_CI_JOBS", get_env(env, "JOBS", ""))
        set_env(env, "CXX_CI_GATE_INDEX", str(index))
        set_env(env, "CXX_CI_GATE_TOTAL", str(total))
        returncode = run_script_command(
            command, cfg["root"], gate["timeout_sec"], env,
            log_dir=log_dir,
            log_name="gate-{0:02d}".format(index),
            label="[gate] {0}/{1}".format(index, total),
            root=cfg["root"])
        if returncode != 0:
            failed += 1
    if failed:
        print("[gate] {0}/{1} command(s) failed; pipeline not started".format(
            failed, total))
        return False
    return True
