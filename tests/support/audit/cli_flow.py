# -*- coding: utf-8 -*-
"""audit CLI 集成流程的公共夹具：静默调用入口、读取 summary。

每个流程用例原来各写一遍"构造假工具环境 → mock.patch.dict → redirect_stdout
→ main(...) → 读 summary"；这些步骤与检查内容无关，集中在这里。
"""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.audit.cli import main
from tests.support.audit.fakes import fake_tool_env, write_fake_tool


def run_cli(arguments, bin_dir=None):
    """静默运行 audit CLI，返回退出码。

    Args:
        arguments (list): 命令行参数。
        bin_dir (Path | None): 假工具目录；给出时把 PATH 换成该目录。

    Returns:
        int: 退出码。
    """
    if bin_dir is None:
        with redirect_stdout(io.StringIO()):
            return main(list(arguments))
    env, clear = fake_tool_env(bin_dir)
    with mock.patch.dict(os.environ, env, clear=clear), \
            redirect_stdout(io.StringIO()):
        return main(list(arguments))


def run_cli_stderr(arguments, bin_dir=None):
    """静默运行 audit CLI 并返回 ``(退出码, stderr 文本)``。

    Args:
        arguments (list): 命令行参数。
        bin_dir (Path | None): 假工具目录；给出时把 PATH 换成该目录。

    Returns:
        tuple[int, str]: 退出码与标准错误输出。
    """
    stderr = io.StringIO()
    if bin_dir is None:
        with redirect_stderr(stderr):
            return main(list(arguments)), stderr.getvalue()
    env, clear = fake_tool_env(bin_dir)
    with mock.patch.dict(os.environ, env, clear=clear), \
            redirect_stderr(stderr):
        return main(list(arguments)), stderr.getvalue()


def read_summary(root):
    """读取 audit 运行生成的 reports/summary.json。

    Args:
        root (Path): 项目根目录。

    Returns:
        dict: summary 内容。
    """
    path = Path(root) / "reports" / "summary.json"
    return json.loads(path.read_text(encoding="utf-8"))


def write_tidy_tool(root):
    """准备会记录 argv 的 clang-tidy 假工具。

    Args:
        root (Path): 项目根目录。

    Returns:
        tuple[Path, Path]: (调用记录文件, 假工具 bin 目录)。
    """
    bin_dir = Path(root) / "bin"
    bin_dir.mkdir()
    calls = Path(root) / "tidy-calls.txt"
    write_fake_tool(
        bin_dir, "clang-tidy",
        'echo "$@" >> "{0}"\nexit 0\n'.format(calls),
        '@echo %* >> "{0}"\r\nexit 0'.format(calls))
    return calls, bin_dir
