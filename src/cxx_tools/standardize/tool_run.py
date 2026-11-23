# -*- coding: utf-8 -*-
"""外部工具的调用：唯一直接接触 subprocess 的地方；查找用 shutil.which。"""

import subprocess

from cxx_tools.common.exit_codes import EXIT_COMMAND_MISSING

from ..common import host


def run_tool(command, cwd, input_text=None):
    """运行外部工具并返回退出码、stdout、stderr。

    不用 ``universal_newlines``/``text``：它们按 locale 编码解码，在
    C/POSIX locale 下遇到非 ASCII 输出会直接抛 ``UnicodeDecodeError``。
    统一先收字节，再交给 ``host.decode_output`` 解码（UTF-8 优先、Windows
    退回 locale 编码、最后才宽松替换），不把解码交给子进程层。

    Args:
        command (list): 命令与参数。
        cwd (str): 工作目录。
        input_text (str | None): 需要从 stdin 传入的文本；None 表示不传。

    Returns:
        tuple: ``(退出码, stdout, stderr)``，输出保证是字符串。命令无法
        启动时返回码为 127，stderr 给出原因。
    """
    stdin = subprocess.PIPE if input_text is not None else None
    try:
        process = subprocess.Popen(
            command, cwd=cwd, stdin=stdin, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)
        payload = None
        if input_text is not None:
            payload = input_text.encode("utf-8")
        raw_stdout, raw_stderr = process.communicate(input=payload)
    except OSError as exc:
        return EXIT_COMMAND_MISSING, "", "cannot execute {0}: {1}".format(
            command[0], exc)
    return (process.returncode, host.decode_output(raw_stdout),
            host.decode_output(raw_stderr))
