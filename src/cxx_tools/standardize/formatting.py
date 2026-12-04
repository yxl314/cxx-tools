# -*- coding: utf-8 -*-
"""clang-format 调用。"""

from cxx_tools.common.tools import resolve_tool

from cxx_tools.common.process import run_command

from .errors import StandardizeError

MAX_FORMAT_PASSES = 3


def _executable(cfg):
    """返回 clang-format 可执行文件路径。

    ``validate_style`` 与 ``format_text`` 都要求工具可用；两处各写一遍
    "探测 + 抛 StandardizeError" 会让错误文案分叉。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: ``shutil.which`` 解析到的可执行文件路径。

    Raises:
        StandardizeError: clang-format 不可用。
    """
    executable = resolve_tool(cfg["clang_format"])
    if executable is None:
        raise StandardizeError(
            "clang-format not found: {0}".format(cfg["clang_format"]))
    return executable


def _style_argument(cfg):
    """返回显式 style 参数列表。

    配置了 ``clang_format_config`` 时用 ``-style=file:<path>`` 强制读取该
    文件，不按源文件路径查找 .clang-format；未配置时返回空列表，由
    clang-format 按项目根/源文件位置查找 .clang-format。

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
    executable = _executable(cfg)
    command = [executable, "--assume-filename=" + path]
    command.extend(_style_argument(cfg))
    result = run_command(command, cfg["root"], input_text="int main() {}\n")
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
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
    executable = _executable(cfg)
    command = [executable, "--assume-filename=" + path]
    command.extend(_style_argument(cfg))
    current = text
    for _ in range(MAX_FORMAT_PASSES):
        # stdout 会原样写回源文件：关闭 common 层的行尾归一化，让
        # clang-format 输出的 CRLF 保持 CRLF（纯 LF 文件仍保持 LF）。
        result = run_command(command, cfg["root"], input_text=current,
                             normalize_newlines=False)
        if result.returncode != 0:
            raise StandardizeError(
                "clang-format failed for {0}: {1}".format(
                    path,
                    result.stderr.strip() or result.stdout.strip()))
        if result.stdout == current:
            return current
        current = result.stdout
    return current
