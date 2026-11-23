# -*- coding: utf-8 -*-
"""执行 ``make -n -B`` 并生成原生编译数据库。

调用方注入 ``run``（一般是工具的 run_command/run_tool 包装），本模块只负责
执行、解析与写盘，不打印任何提示。解析口径由 :mod:`cxx_tools.common.
compile_db.make` 提供；make 工具名按平台归一也放在这里。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .. import host
from ..process import CommandResult
from .database import database_path, write_database
from .make import parse_make_compile_commands, parse_make_dry_run


# ---- 生成 ----


def make_tool_name(name: str) -> str:
    """返回本平台实际使用的 make 工具名。

    配置缺省值是 ``make``（为了模板和文档保持简单），Windows 上没有这个
    名字、只有 ``mingw32-make``/``make``/``jom``/``nmake``；缺省值在 Windows
    上换成平台实际的 make 实现。显式配置的其它值原样使用。

    Args:
        name (str): 配置里的 make 名字。

    Returns:
        str: make 可执行文件名。
    """
    if name == "make" and host.is_windows():
        return host.default_make()
    return name


@dataclass
class NativeDatabase:
    """``make -n -B`` 原生生成编译数据库的结果。

    Attributes:
        ok (bool): 命令成功、解析出条目且写盘成功。
        entries (list[dict]): 解析出的条目。
        database (Path | None): 写出的数据库路径。
        result (CommandResult | None): make 的运行结果，供调用方打印输出。
        error (str): 失败类别：``command``/``empty``/``write``；成功为空串。
        detail (str): 写盘失败时的错误文本。
    """

    ok: bool
    entries: list = field(default_factory=list)
    database: Path | None = None
    result: CommandResult | None = None
    error: str = ""
    detail: str = ""


def generate_native_database(make: str, build_dir, run, root=None,
                             mode: str = "strict") -> NativeDatabase:
    """执行 ``make -n -B``，按 UTF-8 解析输出并写出 compile_commands.json。

    不经过 compiledb：它按非 UTF-8 解码 make 输出，工作区路径含中文时会生成
    mojibake 数据库。调用方注入 ``run``（一般是工具的 run_command/run_tool
    包装），本函数只负责执行、解析与写盘，不打印任何提示。

    Args:
        make (str): make 可执行文件路径或命令名。
        build_dir (str | Path): make 的工作目录，也是数据库输出目录。
        run (callable): ``run(command, cwd=...) -> CommandResult``。
        root (Path | None): 项目根目录；严格口径解析相对源文件时使用。
        mode (str): ``strict`` 用 :func:`parse_make_dry_run`（要求源文件已
            存在、输出绝对路径）；``loose`` 用
            :func:`parse_make_compile_commands`（保留命令行原始写法）。

    Returns:
        NativeDatabase: 生成结果；失败时 ``error`` 说明原因。
    """
    result = run([make, "-n", "-B"], cwd=build_dir)
    if result.returncode != 0:
        return NativeDatabase(False, result=result, error="command")
    if mode == "loose":
        entries = parse_make_compile_commands(result.stdout, build_dir)
    else:
        entries = parse_make_dry_run(result.output, build_dir, root)
    if not entries:
        return NativeDatabase(False, result=result, error="empty")
    path = database_path(build_dir)
    try:
        write_database(path, entries)
    except OSError as exc:
        return NativeDatabase(False, entries=entries, result=result,
                              error="write", detail=str(exc))
    return NativeDatabase(True, entries=entries, database=path, result=result)

