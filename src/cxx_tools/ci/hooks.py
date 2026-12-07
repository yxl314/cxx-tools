# -*- coding: utf-8 -*-
"""CI 后置扩展脚本：只执行项目提供的 argv，不解释脚本内部行为。"""

import os

from ..common.config import Reader
from ..common.errors import ConfigError
from .command import run_script_command
from .constants import SCRIPT_TIMEOUT_DEFAULT
from .env import get_env, set_env


_HOOK_KEYS = frozenset(("post", "timeout_sec"))


def parse_hooks(data):
    """解析 ``[hooks]``。

    Args:
        data (dict): 根配置表。

    Returns:
        dict | None: ``{"post": argv, "timeout_sec": int}``；未配置时为 None。

    Raises:
        ConfigError: 表结构、命令或超时非法。
    """
    root_reader = Reader(data, "config")
    if not root_reader.has("hooks"):
        return None
    value = root_reader.table("hooks")
    value.check_keys(_HOOK_KEYS)
    if not value.has("post"):
        raise ConfigError("hooks.post is required")
    return {
        "post": value.string_list("post", allow_empty=False),
        "timeout_sec": value.integer(
            "timeout_sec", SCRIPT_TIMEOUT_DEFAULT, minimum=1),
    }


def run_post_hook(cfg, base_env, pipeline_failed):
    """执行 ``[hooks].post``；失败返回非零。

    Args:
        cfg (dict): 完整配置。
        base_env (dict): 已合并项目环境变量的基础环境。
        pipeline_failed (bool): 阶段循环结束时是否已有失败。

    Returns:
        int: 脚本退出码；未配置 hook 时返回 0。
    """
    hook = cfg.get("hooks")
    if hook is None:
        return 0
    command = hook["post"]
    env = dict(base_env)
    # Windows 上复用大小写变体的已有键名，避免同一变量出现两个键。
    set_env(env, "CXX_CI_RESULT", "failure" if pipeline_failed else "success")
    set_env(env, "CXX_CI_EXIT_CODE", "1" if pipeline_failed else "0")
    set_env(env, "CXX_CI_ROOT", cfg["root"])
    set_env(env, "CXX_CI_BUILD_DIR", cfg["build"])
    set_env(env, "CXX_CI_LOG_DIR", cfg["output"]["dir"])
    set_env(env, "CXX_CI_JOBS", get_env(env, "JOBS", ""))
    set_env(env, "CXX_CI_HOOK_NAME", "post")

    return run_script_command(
        command, cfg["root"], hook["timeout_sec"], env,
        log_dir=os.path.join(cfg["output"]["dir"], "hooks"),
        log_name="post",
        label="[hook] post",
        root=cfg["root"])
