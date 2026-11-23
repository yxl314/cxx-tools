# -*- coding: utf-8 -*-
"""编译数据库新鲜度判断与人类可读的过期提示。

外部预生成的 compile_commands.json 可能滞后于工程文件/源码：这里比对数据库
与项目输入文件的 mtime，严格"比数据库新"才算陈旧（相等不算），避免文件系统
时间精度或生成顺序造成每次都误报。

:func:`check_staleness` 与 :func:`find_stale_input` 返回契约不同（结构化结果
vs 单个路径），但遍历/比对逻辑只有一份：两者都走 :func:`_newest_input`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path


@dataclass(frozen=True)
class StaleInfo:
    """编译数据库与项目文件的 mtime 比对结果。

    Attributes:
        stale (bool): 数据库早于最新的项目输入文件。
        db_mtime (float | None): 数据库修改时间；文件不存在时为 None。
        newest_path (Path | None): 最新的项目输入文件。
        newest_mtime (float | None): 最新项目输入文件的修改时间。
    """

    stale: bool = False
    db_mtime: float | None = None
    newest_path: Path | None = None
    newest_mtime: float | None = None


@dataclass(frozen=True)
class _NewestInput:
    """一次扫描的结果：数据库 mtime 与最新输入文件。

    Attributes:
        db_mtime (float | None): 数据库修改时间；文件不存在时为 None。
        newest_path (Path | None): 扫描到的最新输入文件。
        newest_mtime (float | None): 最新输入文件的修改时间；没有可读输入时
            为 None。
    """

    db_mtime: float | None = None
    newest_path: Path | None = None
    newest_mtime: float | None = None


def _newest_input(db_path: Path, input_files, *,
                  skip_database: bool) -> _NewestInput:
    """:func:`check_staleness`/:func:`find_stale_input` 共用的扫描核心。

    只遍历输入文件一次，记录数据库 mtime 与最新输入文件；比较策略由调用方
    决定（一个要"是否陈旧 + 最新文件"，一个要"最新且更新的文件"）。

    Args:
        db_path (Path): compile_commands.json 路径。
        input_files (Iterable[str | Path]): 参与比对的工程文件/源码。
        skip_database (bool): 是否跳过与数据库自身相同的输入项（数据库被
            误列进输入列表时不应与自己比较）。

    Returns:
        _NewestInput: 数据库 mtime 与最新输入文件。
    """
    database = Path(db_path)
    try:
        db_mtime = database.stat().st_mtime
    except OSError:
        return _NewestInput()
    database_absolute = (
        os.path.abspath(str(database)) if skip_database else None)
    newest_path: Path | None = None
    newest_mtime: float | None = None
    for path in input_files:
        path = Path(path)
        if (database_absolute is not None
                and os.path.abspath(str(path)) == database_absolute):
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if newest_mtime is None or mtime > newest_mtime:
            newest_path, newest_mtime = path, mtime
    return _NewestInput(db_mtime, newest_path, newest_mtime)


def check_staleness(db_path: Path, input_files) -> StaleInfo:
    """比对编译数据库与项目输入文件的修改时间。

    严格"比数据库新"才算陈旧（相等不算），避免文件系统时间精度或生成顺序
    造成每次都误报。

    Args:
        db_path (Path): compile_commands.json 路径。
        input_files (Iterable[str | Path]): 参与比对的工程文件/源码。

    Returns:
        StaleInfo: 新鲜度比对结果；数据库不存在时 ``stale=False``。
    """
    scan = _newest_input(db_path, input_files, skip_database=False)
    if scan.db_mtime is None:
        return StaleInfo()
    if scan.newest_mtime is None:
        return StaleInfo(False, scan.db_mtime)
    return StaleInfo(scan.db_mtime < scan.newest_mtime, scan.db_mtime,
                     scan.newest_path, scan.newest_mtime)


def find_stale_input(db_path: Path, input_files):
    """返回比编译数据库更新的最新输入文件。

    Args:
        db_path (Path): compile_commands.json 路径。
        input_files (Iterable[str | Path]): 参与比对的工程文件/源码；数据库
            自身即使出现在列表里也会被跳过。

    Returns:
        Path | None: 比数据库新的最新一个输入文件；数据库不存在或不陈旧时
        为 None。
    """
    scan = _newest_input(db_path, input_files, skip_database=True)
    if (scan.db_mtime is None or scan.newest_mtime is None
            or scan.newest_mtime <= scan.db_mtime):
        return None
    return scan.newest_path


def format_staleness(info: StaleInfo, db_path: Path) -> str:
    """生成人类可读的"数据库过期"说明。

    Args:
        info (StaleInfo): :func:`check_staleness` 的结果。
        db_path (Path): 编译数据库路径。

    Returns:
        str: 一行说明，含数据库与最新项目文件的时间。
    """

    def _format(value: float | None) -> str:
        """把时间戳格式化成可读文本。"""
        if value is None:
            return "（未知）"
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")

    return ("编译数据库可能过期：{0}（{1}）早于项目文件 {2}（{3}）".format(
        db_path, _format(info.db_mtime), info.newest_path,
        _format(info.newest_mtime)))
