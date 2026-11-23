# -*- coding: utf-8 -*-
"""CI 后置扩展脚本：只执行项目提供的 argv，不解释脚本内部行为。"""

import os
import sys

from cxx_tools.common.process import run_script

from ..common.config import Reader
from ..common.errors import ConfigError


_HOOK_KEYS = frozenset(("post", "timeout_sec"))
_DEFAULT_TIMEOUT = 300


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
            "timeout_sec", _DEFAULT_TIMEOUT, minimum=1),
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
