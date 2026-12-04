# -*- coding: utf-8 -*-
"""clang-tidy 检查。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re

from ...common import host
from ...common.compile_db.constants import (DB_FILENAME,
                                             TRANSLATION_UNIT_SUFFIXES)
from ...common.compile_db.database import (database_source_files, load_entries,
                                           write_database)
from ...common.compile_db.tidy import (clean_database_entries,
                                       framework_header_advice,
                                       is_mingw_compiler,
                                       tidy_target_arguments)
from ...common.tools import require_tool_candidates
from ..build import Builder
from ..config.model import Config
from ..errors import BuildError
from ...common.errors import ConfigError
from ...common.paths import display_path, ensure_dir
from ...common.process import CommandResult, run_command
from ..report import error_result
from ..sources import iter_sources
from ..types import CheckResult
from ..rules import TIDY_GROUPS


def tidy_checks(groups: dict[str, bool]) -> list[str]:
    """按启用的组展开 clang-tidy 检查项（报告与 dry-run 共用）。

    Args:
        groups (dict[str, bool]): 组开关。

    Returns:
        list[str]: 去重后的检查项；始终以 ``-*`` 开头清空默认集合。
    """
    checks = ["-*"]
    for name, members in TIDY_GROUPS.items():
        if not groups.get(name):
            continue
        for check in members:
            if check not in checks:
                checks.append(check)
    return checks


def tidy_header_filter(sources: list[str]) -> str:
    """根据项目源码目录生成 HeaderFilterRegex（报告与 dry-run 共用）。

    clang-tidy 的 HeaderFilterRegex 只影响头文件诊断；生成规则与项目文档
    推荐的 ``^(./|../)*(src|include)/...`` 一致，避免把第三方头文件带进来。

    Args:
        sources (list[str]): ``project.sources``。

    Returns:
        str: 头文件过滤正则；源码目录为 ``.``/空时退回 ``.*``。
    """
    if not sources or any(item in (".", "./") for item in sources):
        return ".*"
    names = []
    for item in sources:
        name = item.replace("\\", "/").strip("/")
        if not name:
            continue
        names.append(re.escape(name))
    if not names:
        return ".*"
    return r"^(\./|\.\./)*(" + "|".join(names) + r")/([^.]|\.[^./])"


def _generated_tidy_config(cfg: Config) -> tuple[dict, str]:
    """生成传给 clang-tidy 的配置和可读的 JSON 参数。

    配置完全来自 cxx_tools.audit 自己的 groups，不读取项目 .clang-tidy。使用
    ``--config`` 内联 JSON，不落盘到用户项目目录。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        tuple[dict, str]: 配置字典，以及 ``--config=`` 后的参数值。
    """
    checks = tidy_checks(cfg.tidy.groups)
    config = {
        "Checks": ",".join(checks),
        "HeaderFilterRegex": tidy_header_filter(cfg.project.sources),
        "SystemHeaders": False,
    }
    return config, json.dumps(config, ensure_ascii=False,
                              separators=(",", ":"))


def resolve_clang_tidy(cfg: Config) -> str:
    """按 ``[tidy].clang_tidy`` 候选顺序探测 clang-tidy。

    候选来自配置解析：字符串配置是单元素列表，数组配置按书写顺序探测。
    预检（registry）和运行期（:func:`run_tidy`）共用这一份解析，避免
    "预检说能找到、运行时说找不到"。探测复用公共层的
    :func:`cxx_tools.common.tools.resolve_tool`，异常类型与文案留在 audit。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        str: 第一个可用可执行文件路径。

    Raises:
        ConfigError: 所有候选都不在 PATH 中；错误信息列出已试候选。
    """
    return require_tool_candidates(
        cfg.tidy.clang_tidy, "clang-tidy", ConfigError,
        hint="（可写版本化命令名如 clang-tidy-17，或在 [tidy].clang_tidy "
             "用数组按序探测）")


# clang-tidy 诊断解析、框架头判定与"版本/框架不兼容"建议的实现集中在
# common.compile_db.tidy（standardize 用同一份）；本模块只提供按检查结果
# 列表取建议的工具适配与私有名转发。
def _prepare_tidy_compile_db(
        compile_db: Path, extra_args: list[str],
        cfg: Config) -> tuple[Path, list[str], list[str]]:
    """为 clang-tidy 清洗编译数据库，并准备平台兼容的额外参数。

    qmake/gcc 工程生成的编译数据库不能原样交给 clang-tidy：

    1. **PCH 引用**：``precompile_header`` 会给每条命令追加
       ``-include <TARGET>``（POSIX qmake）或 ``-include release/pch.h``
       （Windows win32-g++，同级有 ``pch.h.gch``）；clang 不认 gcc 的
       ``.gch`` 机制，会对每个文件报 file not found。判定保守（见
       :func:`cxx_tools.common.compile_db.tidy.is_pch_include`），真实存在的头文件
       不会被删除。POSIX 与 Windows 都要清洗。
    2. **GCC 私有参数**：``-mthreads``、``-Wa,...`` 等 clang 不认识的参数会让
       clang-tidy 直接拒绝整份编译命令；同样不按平台分流。
    3. **MinGW target**（仅 Windows）：clang-tidy 默认 target 是 MSVC ABI，
       而 qmake 工程用 MinGW libstdc++；从数据库检测 MinGW/GCC 编译器后追加
       ``--target``（能推出 MinGW 根时再追加 ``--gcc-toolchain``）。用户
       ``[tidy] extra_args`` 里已显式给出的参数不重复追加。

    清洗后的数据库写到 ``<数据库目录>/clang-tidy-db/compile_commands.json``，
    原始文件不动；没有需要清洗的条目时直接返回原数据库（POSIX 上无副作用）。

    Args:
        compile_db (Path): 原始 compile_commands.json。
        extra_args (list[str]): 用户配置的 clang-tidy 额外参数。
        cfg (Config): 完整配置对象（读取 ``project.target``）。

    Returns:
        tuple[Path, list[str], list[str]]: 实际使用的数据库、自动追加的
        clang-tidy 参数，以及写入报告的可读提示。
    """
    notes: list[str] = []
    entries = load_entries(compile_db)
    if entries is None:
        return compile_db, [], notes

    prepared, changed, compilers = clean_database_entries(
        entries, compile_db, cfg.project.target)

    mingw = None
    if host.is_windows():
        mingw = next((item for item in compilers if is_mingw_compiler(item)),
                     None)
    extra: list[str] = []
    if mingw is not None:
        extra = tidy_target_arguments(mingw, extra_args)

    if not changed and mingw is None:
        return compile_db, extra, notes

    target_dir = compile_db.parent / "clang-tidy-db"
    prepared_path = target_dir / DB_FILENAME
    try:
        write_database(prepared_path, prepared)
    except OSError:
        notes.append(
            "WARNING: 无法写出清洗后的编译数据库（{0}），将直接使用原数据库；"
            "若 tidy 报 clang-diagnostic-error，请检查构建参数".format(
                target_dir))
        return compile_db, extra, notes
    if changed:
        notes.append(
            "已为 clang-tidy 清洗编译数据库：剔除 GCC 专属参数与 qmake PCH "
            "-include 引用（{0}）".format(prepared_path))
    if mingw is not None:
        notes.append(
            "检测到 MinGW/GCC 编译器，已为 clang-tidy 追加兼容参数：{0}".format(
                " ".join(extra) or "（无）"))
    return prepared_path, extra, notes


def _limit_to_database(files: list[Path], compile_db: Path):
    """只保留编译数据库登记过的 TU，并统计被跳过的文件数。

    Args:
        files (list[Path]): 候选 C/C++ 源文件。
        compile_db (Path): 编译数据库路径。

    Returns:
        tuple[list[Path], int]: 选中文件与无编译命令而跳过的文件数。
    """
    db_files = database_source_files(compile_db)
    if db_files is None:
        return files, 0
    selected = []
    skipped = 0
    for path in files:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in db_files:
            selected.append(path)
        else:
            skipped += 1
    return selected, skipped


def _write_tidy_report(cfg: Config, report: Path, files: list[Path],
                       groups: list[str], skipped_files: int,
                       generated: dict, mingw_args: list[str],
                       db_notes: list[str], advice: str,
                       outputs: list[tuple[Path, CommandResult]]):
    """把 clang-tidy 运行头、诊断与建议写入报告。

    Args:
        cfg (Config): 完整配置对象。
        report (Path): 报告路径。
        files (list[Path]): 实际检查的文件。
        groups (list[str]): 启用的检查组。
        skipped_files (int): 因无编译命令跳过的文件数。
        generated (dict): 生成的 clang-tidy 配置。
        mingw_args (list[str]): 自动追加的 MinGW 参数。
        db_notes (list[str]): 编译数据库提示。
        advice (str): 框架头兼容建议；空串表示无。
        outputs (list[tuple[Path, CommandResult]]): 文件与命令结果。
    """
    with report.open("w", encoding="utf-8") as fh:
        fh.write("# clang-tidy\n")
        fh.write(
            "# 文件: {0}  组: {1}  编译库外跳过: {2}\n".format(
                len(files), ",".join(groups) or "（无）", skipped_files))
        fh.write("# 检查: {0}\n".format(generated["Checks"]))
        fh.write("# HeaderFilterRegex: {0}\n".format(
            generated["HeaderFilterRegex"]))
        if mingw_args:
            fh.write("# MinGW 兼容参数: {0}\n".format(" ".join(mingw_args)))
        for note in db_notes:
            fh.write("# {0}\n".format(note))
        if advice:
            fh.write("# 建议: {0}\n".format(advice))
        fh.write("\n")
        for path, result in sorted(outputs, key=lambda x: str(x[0])):
            fh.write(f"## {display_path(path, cfg.project.root)}  "
                     f"[exit={result.returncode}]\n")
            fh.write((result.output or "（无诊断）") + "\n\n")


def _count_tidy_diagnostics(outputs: list[tuple[Path, CommandResult]]):
    """统计 error/warning 行数与失败命令数。

    Args:
        outputs (list[tuple[Path, CommandResult]]): 文件与命令结果。

    Returns:
        tuple[int, int, int]: ``(errors, warnings, failed_commands)``。
    """
    errors = 0
    warnings = 0
    failed_commands = 0
    for _, result in outputs:
        if not result.ok:
            failed_commands += 1
        for line in result.output.splitlines():
            if "error:" in line:
                errors += 1
            elif "warning:" in line:
                warnings += 1
    return errors, warnings, failed_commands


def _tidy_summary(files: list[Path], skipped_files: int,
                  errors: int, warnings: int, failed_commands: int,
                  db_notes: list[str], advice: str) -> str:
    """生成检查摘要，包含跳过、失败命令与兼容性提示。

    Args:
        files (list[Path]): 实际检查的文件。
        skipped_files (int): 因无编译命令跳过的文件数。
        errors (int): error 行数。
        warnings (int): warning 行数。
        failed_commands (int): 失败命令数。
        db_notes (list[str]): 编译数据库提示。
        advice (str): 框架头兼容建议；空串表示无。

    Returns:
        str: 单行摘要。
    """
    summary = f"{len(files)} 个文件，{errors} 个错误，{warnings} 个警告"
    if skipped_files:
        summary += f"，跳过 {skipped_files} 个无编译命令的文件"
    if failed_commands:
        summary += f"，{failed_commands} 条命令失败"
    if any(note.startswith("WARNING") for note in db_notes):
        summary += "，编译数据库 WARNING（详见报告）"
    if advice:
        summary += "，疑似 clang 版本/框架不兼容（建议见报告）"
    return summary


def run_tidy(cfg: Config) -> CheckResult:
    """按 cxx_tools.audit 的组开关生成配置并运行 clang-tidy。

    不读取、不修改项目根目录的 .clang-tidy；检查集合来自
    ``cfg.tidy.groups``，通过 ``--config`` 内联传给 clang-tidy。项目和
    cxx_tools.ci 的 tidy 文件因此不会影响审计结果。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        CheckResult: 检查结果；工具缺失、命令失败或诊断超阈值时失败。
    """
    report = cfg.tidy.report
    ensure_dir(report.parent)
    if not any(cfg.tidy.groups.values()):
        # 没有任何组打开时，不能让 clang-tidy 在空检查集上静默通过。
        return error_result(
            report, "tidy", "clang-tidy",
            "tidy.groups must enable at least one group")
    try:
        clang_tidy = resolve_clang_tidy(cfg)
    except ConfigError as exc:
        return error_result(report, "tidy", "clang-tidy", str(exc))
    build = Builder(cfg)
    try:
        compile_db = build.ensure_compile_commands()
    except BuildError as exc:
        return error_result(report, "tidy", "clang-tidy", str(exc))
    # 数据库校验/回退/新鲜度提示要落进报告：用户需要知道本次用的是原生
    # 解析器还是既有数据库。
    db_notes = list(build.compile_db_notes)

    roots = iter_sources(cfg.project.root, cfg.project.sources, cfg.project.excludes)
    files = [p for p in roots if p.suffix.lower() in TRANSLATION_UNIT_SUFFIXES]
    if not files:
        return error_result(report, "tidy", "clang-tidy", "没有找到 C/C++ 源文件")

    # 只对编译数据库里登记过的 TU 运行 clang-tidy。不在数据库里的文件通常意味着
    # 本次构建不编译它（其他平台/未启用的可选源文件）：clang-tidy -p 找不到对应
    # 编译命令时会退回猜测参数，产生 clang-diagnostic-error 之类的假诊断，还会
    # 把统计数虚高。
    candidate_count = len(files)
    files, skipped_files = _limit_to_database(files, compile_db)
    if not files:
        return error_result(
            report, "tidy", "clang-tidy",
            "compile_commands 中没有可审计的 TU"
            f"（{candidate_count} 个源文件均无编译命令）")

    compile_db, mingw_args, prepare_notes = _prepare_tidy_compile_db(
        compile_db, cfg.tidy.extra_args, cfg)
    db_notes.extend(prepare_notes)
    generated, config_arg = _generated_tidy_config(cfg)
    base = [
        # 用 PATH 解析后的实际路径，而不是配置里的裸命令名：Windows 的
        # CreateProcess 不按 PATHEXT 解析 .bat/.cmd 包装（npm 安装的
        # clang-tidy 就是这种），裸名可能被解析到同名的其它可执行文件上。
        # 候选列表已在上面按序探测，这里直接用第一个可用的路径。
        clang_tidy,
        "-p", str(compile_db.parent),
        "--quiet",
        "--config=" + config_arg,
    ]
    base.extend(mingw_args)
    base.extend(cfg.tidy.extra_args)

    def _one(path: Path) -> tuple[Path, CommandResult]:
        """执行单个文件的 clang-tidy 检查。"""
        cmd = base + [str(path)]
        return path, run_command(cmd, cwd=cfg.project.root)

    outputs: list[tuple[Path, CommandResult]] = []
    with ThreadPoolExecutor(max_workers=cfg.project.jobs) as pool:
        futures = [pool.submit(_one, p) for p in files]
        for fut in as_completed(futures):
            outputs.append(fut.result())

    groups = [name for name, enabled in cfg.tidy.groups.items() if enabled]
    # 版本/框架不兼容的定向建议：只有错误集中在系统/框架头且属于
    # parse/undeclared 类才给出，普通源码错误不会命中。
    advice = framework_header_advice(
        (result.output or "" for _path, result in outputs),
        cfg.project.root)
    _write_tidy_report(cfg, report, files, groups, skipped_files,
                       generated, mingw_args, db_notes, advice, outputs)
    errors, warnings, failed_commands = _count_tidy_diagnostics(outputs)

    diagnostics_ok = errors == 0 and (warnings == 0 or not cfg.tidy.fail_on_warnings)
    ok = bool(outputs) and failed_commands == 0 and diagnostics_ok
    summary = _tidy_summary(files, skipped_files, errors, warnings,
                             failed_commands, db_notes, advice)
    details = list(db_notes)
    if advice:
        details.append("建议: " + advice)
    return CheckResult("tidy", report, ok, summary,
                       details="\n".join(details))
