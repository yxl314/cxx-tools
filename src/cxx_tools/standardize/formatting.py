# -*- coding: utf-8 -*-
"""clang-format 调用。"""

import shutil

from .errors import StandardizeError
from .tool_run import run_tool

MAX_FORMAT_PASSES = 3


def _style_argument(cfg):
    """返回显式 style 参数列表。

    配置了 ``clang_format_config`` 时用 ``-style=file:<path>`` 强制读取该
    文件（不再按源文件路径向上查找 .clang-format）；未配置时返回空列表，
    由 clang-format 按项目根/源文件位置查找 .clang-format。

    Args:
        cfg (dict): 完整配置。

    Returns:
        list[str]: 额外的 clang-format 参数。
    """
    config = cfg.get("clang_format_config")
    if not config:
        return []
    return ["-style=file:" + config]


def validate_style(cfg, path):
    """用一次探测校验 clang-format 配置是否有效。

    未配置 ``clang_format_config`` 时校验项目根/就近的 .clang-format；
    配置了则校验该文件。

    Args:
        cfg (dict): 完整配置。
        path (str): 用于触发配置文件查找的探测文件名。

    Raises:
        StandardizeError: clang-format 不可用，或配置文件无法解析。
    """
    executable = shutil.which(cfg["clang_format"])
    if executable is None:
        raise StandardizeError(
            "clang-format not found: {0}".format(cfg["clang_format"]))
    command = [executable, "--assume-filename=" + path]
    command.extend(_style_argument(cfg))
    code, stdout, stderr = run_tool(command, cfg["root"], "int main() {}\n")
    if code != 0:
        detail = stderr.strip() or stdout.strip()
        if cfg.get("clang_format_config"):
            raise StandardizeError(
                "invalid clang-format config: {0}".format(detail))
        raise StandardizeError(
            "invalid .clang-format: {0}".format(detail))


def format_text(cfg, path, text):
    """用 clang-format 处理文本，不写回源文件。

    clang-format 从 stdin 读取内容，--assume-filename 保证它按源文件路径
    查找 .clang-format。clang-format 对少数输入不是一次幂等的（例如先展开
    大括号、再调整行尾注释间距），因此这里做有上限的收敛：输出仍变化时
    继续格式化，直到稳定或达到 ``MAX_FORMAT_PASSES``。

    Args:
        cfg (dict): 完整配置。
        path (str): 源文件绝对路径。
        text (str): 源文件文本。

    Returns:
        str: 格式化后的文本。

    Raises:
        StandardizeError: clang-format 不可用或执行失败。
    """
    executable = shutil.which(cfg["clang_format"])
    if executable is None:
        raise StandardizeError(
            "clang-format not found: {0}".format(cfg["clang_format"]))
    command = [executable, "--assume-filename=" + path]
    command.extend(_style_argument(cfg))
    current = text
    for _ in range(MAX_FORMAT_PASSES):
        code, stdout, stderr = run_tool(command, cfg["root"], current)
        if code != 0:
            raise StandardizeError(
                "clang-format failed for {0}: {1}".format(
                    path, stderr.strip() or stdout.strip()))
        if stdout == current:
            return current
        current = stdout
    return current
