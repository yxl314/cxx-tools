# -*- coding: utf-8 -*-
"""audit CLI 集成流程的公共夹具：静默调用入口、读取 summary。

集中封装与检查内容无关的固定步骤：构造假工具环境 → mock.patch.dict →
redirect_stdout → main(...) → 读 summary。
"""

import io
import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cxx_tools.audit.cli import main
from tests.support.audit.fakes import fake_tool_env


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


def read_summary(root):
    """读取 audit 运行生成的 reports/summary.json。

    Args:
        root (Path): 项目根目录。

    Returns:
        dict: summary 内容。
    """
    path = Path(root) / "reports" / "summary.json"
    return json.loads(path.read_text(encoding="utf-8"))


# 假 clang-tidy 的 Python 实现：记录 argv，并把 ``--config-file=`` 指向的
# JSON 内容一起写进 calls 文件（run_tidy 运行结束后会删除该临时文件，测试
# 只能在替身被调用的当下读取）。
_TIDY_FAKE_CODE = """\
import sys
from pathlib import Path

calls = Path({calls!r})
arguments = list(sys.argv[1:])
recorded = [" ".join(arguments)]
for argument in arguments:
    if argument.startswith("--config-file="):
        config = Path(argument.split("=", 1)[1])
        recorded.append(config.read_text(encoding="utf-8").strip())
calls.write_text("\\n".join(recorded) + "\\n", encoding="utf-8")
"""


def write_tidy_tool(root):
    """准备会记录 argv 的 clang-tidy 假工具（跨平台可执行）。

    Windows 的 ``CreateProcess`` 不能执行 POSIX sh 脚本（无 shebang 支持）：
    只写 ``clang-tidy`` 无扩展名文件会让 ``shutil.which`` 选中一个跑不起来的
    文件，calls 记录永远不会写出（win11 回归）。因此两个平台都用 Python
    替身：POSIX 写带 ``#!<解释器>`` 的 ``clang-tidy`` 启动器，Windows 写
    ``clang-tidy.cmd`` 包装 + ``clang-tidy-fake.py`` 转发器，且**不写**
    无扩展名脚本，保证 ``which`` 只能选中可执行入口。``.cmd`` 用
    ``newline=""`` 写，避免 Windows 文本模式把 ``\r\n`` 翻成 ``\r\r\n``。

    Args:
        root (Path): 项目根目录。

    Returns:
        tuple[Path, Path]: (调用记录文件, 假工具 bin 目录)。
    """
    bin_dir = Path(root) / "bin"
    bin_dir.mkdir()
    calls = Path(root) / "tidy-calls.txt"
    code = _TIDY_FAKE_CODE.format(calls=str(calls))
    (bin_dir / "clang-tidy-fake.py").write_text(code, encoding="utf-8")
    if os.name == "nt":
        wrapper = bin_dir / "clang-tidy.cmd"
        wrapper.write_text(
            "@echo off\r\n"
            '"{0}" "%~dp0clang-tidy-fake.py" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n".format(sys.executable),
            encoding="utf-8", newline="")
        return calls, bin_dir
    launcher = bin_dir / "clang-tidy"
    launcher.write_text(
        "#!" + sys.executable + "\n" + code, encoding="utf-8")
    launcher.chmod(0o755)
    return calls, bin_dir
