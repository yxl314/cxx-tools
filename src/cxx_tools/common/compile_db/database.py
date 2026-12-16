# -*- coding: utf-8 -*-
"""编译数据库读写、查找与健全性校验。

数据库文件本身是标准 compile_commands.json：这里负责按 UTF-8（容忍 BOM）
读取、UTF-8 写出、在候选目录里查找，以及在做 clang-tidy 等消费前做结构/
路径/编码校验并给出可操作的错误文案。

校验只收集问题、不决定是否致命：audit 对显式数据库报配置错误，standardize
只告警并在编码损坏时回退重新生成，策略留在各自工具里。
"""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tempfile
import time

from ..paths import path_key
from .constants import DB_FILENAME, PROBLEM_LIMIT
from .entries import (entry_arguments, entry_directory,
                      entry_include_dirs, entry_is_encoding_damaged,
                      entry_path_problem)


# ---- 读写与查找 ----

#: 读取/替换遇到 Windows 瞬时共享冲突时的重试次数与间隔（秒）。
_READ_ATTEMPTS = 5
_REPLACE_ATTEMPTS = 5
_RETRY_DELAY = 0.01


def load_entries(path: Path) -> list | None:
    """读取 compile_commands.json 的原始条目列表。

    Args:
        path (Path): 数据库路径。

    Returns:
        list | None: JSON 数组内容；文件不可读、不是 JSON 或不是数组时为 None。
    """
    # Windows 上另一个进程正用 ``os.replace`` 换掉目标文件的瞬间，``open``
    # 可能拿到短暂的共享冲突（PermissionError）：此时数据库本身仍是完整的
    # 旧库或新库。有限重试避免把这种瞬时状态误判成"数据库损坏"（Linux 上
    # rename 是原子的，不会触发）。
    text = None
    for attempt in range(_READ_ATTEMPTS):
        try:
            # utf-8-sig：Windows 工具（PowerShell/记事本等）可能给 JSON 加 BOM，
            # json.loads 不接受 BOM 字符，但 UTF-8 BOM 本身是合法的文件头。
            text = Path(path).read_text(encoding="utf-8-sig")
            break
        except PermissionError:
            if attempt + 1 >= _READ_ATTEMPTS:
                return None
            time.sleep(_RETRY_DELAY)
        except (OSError, UnicodeDecodeError):
            return None
    try:
        entries = json.loads(text)
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    return entries


def database_path(directory) -> Path:
    """返回目录下 compile_commands.json 的路径（不检查存在性）。

    Args:
        directory (str | Path): 数据库所在目录。

    Returns:
        Path: 数据库路径。
    """
    return Path(directory) / DB_FILENAME


def load_database(directory) -> list | None:
    """读取目录下的 compile_commands.json。

    Args:
        directory (str | Path | None): 数据库所在目录；None 时返回 None。

    Returns:
        list | None: 条目列表；不可用时为 None。
    """
    if directory is None:
        return None
    return load_entries(database_path(directory))


def write_database(path: Path, entries: list) -> None:
    """以 UTF-8 原子写出编译数据库（保留非 ASCII 字符、缩进 2）。

    直接 ``open(path, "w") + json.dump`` 是多段写入：写到一半被 Ctrl-C/磁盘
    满/进程终止会留下截断的 JSON，下一次运行报「数据库损坏」；并发读者也会
    读到半个文件。同层其它写者（standardize/staging、pkg 产物）都是"同目录
    唯一临时文件 + ``os.replace``"：这里沿用同一约定，目标路径要么是旧库、
    要么是完整新库。临时文件由 :func:`tempfile.mkstemp` 排他创建，两个进程
    同时写同一 ``build_dir`` 时不会互相踩临时文件。

    Args:
        path (Path): 目标路径。
        entries (list): JSON 数组内容。

    Raises:
        OSError: 创建目录、写临时文件或原子替换失败；失败后临时文件已删除，
            目标文件保持原样。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(entries, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        _replace_with_retry(temporary, str(path))
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _replace_with_retry(source, destination):
    """原子替换；Windows 上被其它进程短暂占用时有限重试。

    Windows 的 ``os.replace``（MoveFileEx）在目标或临时文件仍被其它进程打开
    时会失败；并发读者/写者场景下这是瞬时状态，重试即可，不能把它当成写库
    失败（否则 CI 里偶发的编译数据库写失败会变成随机红）。

    Args:
        source (str): 临时文件路径。
        destination (str): 目标路径。

    Raises:
        OSError: 重试耗尽后仍失败。
    """
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt + 1 >= _REPLACE_ATTEMPTS:
                raise
            time.sleep(_RETRY_DELAY)


def find_database(directories) -> str | None:
    """在候选目录里查找 compile_commands.json，返回所在目录。

    Args:
        directories (Iterable[str | Path]): 候选目录，按顺序优先。

    Returns:
        str | None: 数据库所在目录的绝对路径；都没找到时为 None。
    """
    seen = set()
    for directory in directories:
        if directory is None:
            continue
        absolute = os.path.abspath(str(directory))
        if absolute in seen:
            continue
        seen.add(absolute)
        if database_path(absolute).is_file():
            return absolute
    return None


def database_source_files(path: Path) -> set[Path] | None:
    """返回编译数据库里登记过的源文件集合。

    条目 ``file``/``directory`` 可以含 NUL 等非法路径字符（JSON 允许
    ``\\u0000`` 转义）。非法性按路径文本显式检测（:func:`entry_path_problem`），
    不能依赖 ``Path.resolve()`` 抛异常——Windows 的 ``resolve()`` 对含 NUL 的
    路径可能只做词法规范化、不报错，会把 ``a\\0b/main.cpp`` 当成有效文件。
    这类条目直接跳过，不让"读取已登记源文件"的调用方收到非法路径或
    ``ValueError``。

    Args:
        path (Path): compile_commands.json 路径。

    Returns:
        set[Path] | None: 绝对路径集合；数据库无法读取/解析时为 None。
    """
    entries = load_entries(path)
    if entries is None:
        return None
    files: set[Path] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw = entry.get("file")
        if not raw:
            continue
        if entry_path_problem(raw) is not None:
            # file 本身非法：先拦下，避免后续 Path 拼装把坏路径当有效文件。
            continue
        if entry_path_problem(entry.get("directory")) is not None:
            # directory 非法时条目整体不可用（规范要求 directory 必填）。
            continue
        source = Path(str(raw))
        if not source.is_absolute():
            directory = entry.get("directory")
            if not directory:
                continue
            source = Path(str(directory)) / source
        try:
            files.add(source.resolve())
        except OSError:
            files.add(source)
        except ValueError:
            # 含 NUL 等非法字符：不是可用的源文件条目，跳过（校验层会报出）。
            continue
    return files


# ---- 校验 ----

@dataclass
class DatabaseReport:
    """编译数据库健全性校验结果。

    Attributes:
        path (Path): 被校验的数据库路径。
        readable (bool): 文件可读且顶层是 JSON 数组。
        entries (int): 条目数量。
        encoding_damaged (bool): 任一路径/命令带 latin-1 乱码特征。
        problems (list[str]): 面向用户的问题描述（含条目序号）；有数量上限。
        missing_files (list[str]): 不存在的 ``file`` 样例（去重、最多 5 条）。
        missing_file_count (int): ``file`` 不存在的条目数。
        missing_include_dirs (list[str]): 缺失的 include 目录样例（去重）。
        missing_include_dir_count (int): 缺失的 include 目录数（去重）。
    """

    path: Path
    readable: bool = False
    entries: int = 0
    encoding_damaged: bool = False
    problems: list[str] = field(default_factory=list)
    missing_files: list[str] = field(default_factory=list)
    missing_file_count: int = 0
    missing_include_dirs: list[str] = field(default_factory=list)
    missing_include_dir_count: int = 0


def _append_sample(samples: list[str], value: str) -> None:
    """收集问题样例（去重 + 数量上限）。

    Args:
        samples (list[str]): 结果列表。
        value (str): 新样例。
    """
    if len(samples) < PROBLEM_LIMIT and value not in samples:
        samples.append(value)


def _truncate_problems(report: DatabaseReport) -> None:
    """把问题列表截到上限并追加说明。

    Args:
        report (DatabaseReport): 结果对象。
    """
    report.problems = report.problems[:PROBLEM_LIMIT]
    report.problems.append("（问题过多，仅列前 {0} 条）".format(PROBLEM_LIMIT))


def _resolve_path(base: Path, value: str) -> Path:
    """解析数据库里的路径。

    Args:
        base (Path): 条目 ``directory``（或数据库所在目录）。
        value (str): 路径原始值。

    Returns:
        Path: 绝对路径或相对 ``base`` 拼接后的路径。
    """
    path = Path(value)
    if path.is_absolute():
        return path
    return base / path


def inspect_database(path: Path) -> DatabaseReport:
    """校验编译数据库并返回结构化报告。

    检查项：条目 ``directory``/``file`` 必填、``file`` 存在、
    ``-I``/``-isystem`` 等目录存在、路径/命令是否带 latin-1 乱码特征、
    条目是否缺 ``command``/``arguments``。空数据库不算损坏；
    ``missing_files``/``missing_include_dirs`` 只作为样例收集，是否致命由
    各工具按自己的策略决定（audit 对显式数据库报配置错误，standardize 只
    告警并在编码损坏时回退重新生成）。

    Args:
        path (Path): compile_commands.json 路径。

    Returns:
        DatabaseReport: 校验结果。
    """
    path = Path(path)
    report = DatabaseReport(path)
    entries = load_entries(path)
    if entries is None:
        return report
    report.readable = True
    report.entries = len(entries)
    seen_include_dirs: set[str] = set()
    for index, entry in enumerate(entries):
        label = "第 {0} 条".format(index + 1)
        if not isinstance(entry, dict):
            report.problems.append("{0}不是 JSON 对象".format(label))
            if len(report.problems) >= PROBLEM_LIMIT:
                _truncate_problems(report)
                break
            continue
        # compile_commands 规范要求 directory 必填（相对 file/-I 都按它解析）；
        # entry_directory 的 docstring 承诺校验层会另外报出，这里落实该承诺。
        # 含 NUL 等无法交给文件系统 API 的路径只能按"该条目无效"报出：继续
        # 用 resolve()/is_file() 会抛 ValueError，让诊断本身崩溃（V4 回归）。
        raw_directory = entry.get("directory")
        directory_problem = entry_path_problem(raw_directory)
        if directory_problem is not None:
            report.problems.append(
                "{0}的 directory 无法用于文件系统访问：{1}".format(
                    label, directory_problem))
        elif not isinstance(raw_directory, str) or not raw_directory.strip():
            report.problems.append(
                "{0}缺少 directory 字段（或不是非空字符串）".format(label))
        base = entry_directory(entry, path)
        if entry_is_encoding_damaged(entry):
            report.encoding_damaged = True
            report.problems.append(
                "{0}的路径/命令疑似编码损坏（latin-1 乱码特征）".format(label))
        raw_file = entry.get("file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            report.problems.append("{0}缺少 file 字段".format(label))
        else:
            file_problem = entry_path_problem(raw_file)
            if file_problem is not None:
                report.problems.append(
                    "{0}的 file 无法用于文件系统访问：{1}".format(
                        label, file_problem))
            elif directory_problem is None:
                resolved = _resolve_path(base, raw_file)
                if not resolved.is_file():
                    report.missing_file_count += 1
                    _append_sample(report.missing_files, str(resolved))
                    report.problems.append(
                        "{0}的 file 不存在：{1}".format(label, resolved))
        arguments = entry_arguments(entry)
        if arguments is None:
            # compile_commands 规范要求每条记录至少有一个非空的 command 或
            # arguments；两者都缺时 clang-tidy 对每个文件报难以定位的错误，
            # 这里按数据库结构问题提前拦下。
            report.problems.append(
                "{0}缺少 command 或非空 arguments".format(label))
        else:
            for include in entry_include_dirs(arguments):
                include_problem = entry_path_problem(include)
                if include_problem is not None:
                    report.problems.append(
                        "{0} 的 -I/-isystem 目录无法用于文件系统访问：{1}"
                        .format(label, include_problem))
                    continue
                if directory_problem is not None:
                    # directory 无效时相对 -I 无法可靠解析；已报过条目问题，
                    # 不再补一条误导性的"目录不存在"。
                    continue
                resolved = _resolve_path(base, include)
                if resolved.is_dir():
                    continue
                key = path_key(resolved)
                if key not in seen_include_dirs:
                    seen_include_dirs.add(key)
                    report.missing_include_dir_count += 1
                    _append_sample(report.missing_include_dirs, str(resolved))
                report.problems.append(
                    "{0} 的 -I/-isystem 目录不存在：{1}".format(
                        label, resolved))
        if len(report.problems) >= PROBLEM_LIMIT:
            _truncate_problems(report)
            break
    return report


def validate_database(path: Path) -> list[str]:
    """校验编译数据库，返回问题描述列表；空列表表示通过。

    Args:
        path (Path): compile_commands.json 路径。

    Returns:
        list[str]: 问题描述列表。
    """
    report = inspect_database(path)
    if not report.readable:
        return ["无法按 UTF-8 读取或解析为 JSON 数组：{0}".format(path)]
    return report.problems


def describe_db_problems(path: Path, problems: list[str]) -> str:
    """把校验问题拼成带可操作修复建议的错误信息。

    显式指定的数据库校验失败按配置错误（退出 2）处理；这里按问题类别给出
    修复方向，避免用户只看到 "file not found" 式的间接症状。

    Args:
        path (Path): 校验失败的数据库路径。
        problems (list[str]): :func:`validate_database` 的返回值。

    Returns:
        str: 多行错误信息（含逐条修复建议）。
    """
    lines = ["编译数据库校验失败：{0}".format(path)]
    lines.extend("- " + problem for problem in problems)
    lines.append("修复建议：")
    lines.append(
        "  - 条目 file 或 -I/-isystem 目录不存在：数据库多半来自另一次构建或"
        "另一台机器（源文件移动、构建目录变化后旧数据库即失效）；请重新生成，"
        "或删除 tidy.compile_commands 让 cxx-audit 自动生成（回退到内置 "
        "make -n 解析器）。")
    lines.append(
        "  - 条目缺 directory 或 command/arguments、或类型不正确：数据库不是"
        "标准 compile_commands 生成物（规范要求 directory 必填）；请用 CMake "
        "或本工具重新生成。")
    lines.append(
        "  - 路径/命令疑似 latin-1 乱码：工作区路径含非 ASCII 字符时，"
        "compiledb 等外部工具可能按非 UTF-8 解码（PYTHONUTF8=1 无法修复）；"
        "请删除 tidy.compile_commands 交给内置 UTF-8 解析器重新生成，或重新"
        "生成数据库。")
    lines.append(
        "  - 重新生成时遇到 qmake PCH 冲突：设置 "
        "project.configure_args = [\"-after\", \"CONFIG-=precompile_header\"]。")
    return "\n".join(lines)

