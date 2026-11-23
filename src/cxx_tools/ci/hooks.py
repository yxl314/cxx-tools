# -*- coding: utf-8 -*-
"""CI 后置扩展脚本：只执行项目提供的 argv，不解释脚本内部行为。"""

import os
import sys

from cxx_tools.common.process import run_script

from ..common.errors import ConfigError


_HOOK_KEYS = frozenset(("post", "timeout_sec"))
_DEFAULT_TIMEOUT = 300


def _argv(value, where):
    """读取非空 argv 数组。

    Args:
        value (object): 配置值。
        where (str): 错误信息中的配置位置。

    Returns:
        list[str]: argv。

    Raises:
        ConfigError: 不是非空字符串数组。
    """
    if not isinstance(value, list) or not value:
        raise ConfigError(
            "{0} must be a non-empty list of strings".format(where))
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ConfigError(
                "{0}[{1}] must be a string".format(where, index))
        if not item:
            raise ConfigError(
                "{0}[{1}] must not be empty".format(where, index))
        result.append(item)
    return result


def parse_hooks(data):
    """解析 ``[hooks]``。

    Args:
        data (dict): 根配置表。

    Returns:
        dict | None: ``{"post": argv, "timeout_sec": int}``；未配置时为 None。

    Raises:
        ConfigError: 表结构、命令或超时非法。
    """
    if "hooks" not in data:
        return None
    value = data["hooks"]
    if not isinstance(value, dict):
        raise ConfigError("config.hooks must be a table")
    for key in value:
        if key not in _HOOK_KEYS:
            raise ConfigError("unknown key {0!r} in hooks".format(key))
    if "post" not in value:
        raise ConfigError("hooks.post is required")
    timeout = value.get("timeout_sec", _DEFAULT_TIMEOUT)
    if (not isinstance(timeout, int) or isinstance(timeout, bool)
            or timeout <= 0):
        raise ConfigError("hooks.timeout_sec must be a positive integer")
    return {
        "post": _argv(value["post"], "hooks.post"),
        "timeout_sec": timeout,
    }


def _write_log(cfg, command, returncode, stdout, stderr):
    """把 hook 的完整输出写入 ``<output.dir>/hooks/post.log``。

    Args:
        cfg (dict): 完整配置。
        command (list[str]): 执行命令。
        returncode (int): 退出码。
        stdout (str): 标准输出。
        stderr (str): 标准错误。

    Returns:
        str | None: 日志路径；写入失败时返回 None。
    """
    log_dir = os.path.join(cfg["output"]["dir"], "hooks")
    path = os.path.join(log_dir, "post.log")
    text = "# 命令: {0}\n# 目录: {1}\n# 退出码: {2}\n\n{3}".format(
        " ".join(command), cfg["root"], returncode, stdout)
    if stderr:
        text += "\n[stderr]\n" + stderr
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as stream:
            stream.write(text.replace("\r\n", "\n").replace("\r", "\n"))
        return path
    except OSError as exc:
        sys.stderr.write("[warn] cannot write hook log {0}: {1}\n".format(
            path, exc))
        return None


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
    env["CXX_CI_RESULT"] = "failure" if pipeline_failed else "success"
    env["CXX_CI_EXIT_CODE"] = "1" if pipeline_failed else "0"
    env["CXX_CI_ROOT"] = cfg["root"]
    env["CXX_CI_BUILD_DIR"] = cfg["build"]
    env["CXX_CI_LOG_DIR"] = cfg["output"]["dir"]
    env["CXX_CI_JOBS"] = env.get("JOBS", "")
    env["CXX_CI_HOOK_NAME"] = "post"

    print("[hook] post: {0}".format(" ".join(command)))
    returncode, stdout, stderr = run_script(
        command, cfg["root"], hook["timeout_sec"], env=env)
    if stdout:
        print(stdout.rstrip("\n"))
    if stderr:
        sys.stderr.write(stderr.rstrip("\n") + "\n")
    log_path = _write_log(cfg, command, returncode, stdout, stderr)
    if returncode != 0:
        print("[hook] post failed with exit code {0}".format(returncode))
    if log_path:
        print("[hook] log: {0}".format(log_path))
    return returncode
