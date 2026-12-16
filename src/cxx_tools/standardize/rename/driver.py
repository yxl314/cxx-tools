# -*- coding: utf-8 -*-
"""改名流水线调度。

只读运行：前置检查 → 作用域 → 派生配置 → 全量导出 → 合并终名 → 渲染
→ 写 diff。

应用运行：按 ``rename_swaps`` 的 kind 顺序逐轮"派生配置 → 导出 → 合并 →
落盘 → 编译判卷"；全部 kind 完成后统一重检并做二次导出的幂等检查。任一步
失败只回滚本次实际写过的文件：写之前就检测到外部修改、没写过的文件保持
用户的并发编辑（H3）。
"""

import json
import os
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed

from cxx_tools.common.cpp import strip_cpp_literals
from cxx_tools.common.process import run_command

from .. import diff as diff_module
from .. import discover
from ..compile_db.validate import (prepare_compile_commands,
                                   prepare_tidy_compile_commands)
from ..config import resolve_clang_tidy
from ..errors import StandardizeError
from . import database as database_module
from .. import staging
from . import derived, edits, export, scope as scope_module, verify


# 判定"项目配置里确实配了命名规则"的选项后缀；值为空或 false 不算。
_RULE_SUFFIXES = ("Prefix", "Suffix", "Case", "IgnoredRegexp")

def _kind_key(value):
    """把 kind 规整成可比较的键。

    clang-tidy 的 CheckOption 名（``MacroDefinition``）与诊断里的 kind
    （``macro``）不同，日志又有 ``static variable`` 这种带空格的写法；按
    "小写 + 去非字母数字" 归一，再把宏的两种写法合并。
    """
    key = "".join(ch for ch in str(value or "").lower() if ch.isalnum())
    return {"macrodefinition": "macro"}.get(key, key)


def _fixes_for_kind(fixes, kind):
    """只保留某一 kind 的替换，供分 kind 的改名轮次使用。"""
    target = _kind_key(kind)
    return [fix for fix in fixes if _kind_key(fix.kind) == target]


def _pass_kinds(declared, raw_fixes):
    """确定 apply 的 kind 轮次：声明的 kind + 导出结果里出现的全部 kind。

    判卷（``verify.detect_clean``）按**项目原始配置**统计全部 kind 的违规，
    dry-run 也把全部 kind 的修复写进 diff；apply 若只跑 ``rename_swaps``
    声明的 kind，dry-run 展示过的修复会在重检时报"仍有违规"，导致整体
    回滚（S5）。所以 apply 轮次取导出结果里出现的全部 kind：

    * 声明的 kind 保持配置顺序（使用标记前缀轮次）；
    * 其余 kind 排在后面，用项目原始配置的 clang-tidy 建议直接落成终名。

    ``kind`` 为 None 的替换不参与：这类消息没解析出 kind，无法为它单独
    派生配置（也从未被声明轮次处理过）。

    Args:
        declared (list[str]): ``rename_swaps`` 里声明的 kind（可能重复）。
        raw_fixes (list[RawFix]): 第一次导出得到的全部替换。

    Returns:
        list[str]: 轮次用的 kind 列表（诊断消息里的 kind 原文）。
    """
    known = set()
    ordered = []
    for kind in declared:
        key = _kind_key(kind)
        if key in known:
            continue
        known.add(key)
        ordered.append(kind)
    extras = {}
    for fix in raw_fixes:
        if not fix.kind:
            continue
        key = _kind_key(fix.kind)
        if key in known or key in extras:
            continue
        extras[key] = fix.kind
    return ordered + [extras[key] for key in sorted(extras)]


def _reader():
    """构造带缓存的原始内容读取器。

    Returns:
        callable: 读取函数；把路径规范化后缓存字节内容，同一文件只读一次。
    """
    cache = {}

    def read(path):
        """读取并缓存文件字节。

        Args:
            path (str): 文件路径。

        Returns:
            bytes: 文件内容。

        Raises:
            StandardizeError: 文件读取失败。
        """
        key = os.path.realpath(os.path.abspath(path))
        if key not in cache:
            try:
                with open(key, "rb") as stream:
                    cache[key] = stream.read()
            except OSError as exc:
                raise StandardizeError(
                    "cannot read {0}: {1}".format(path, exc))
        return cache[key]

    return read


def _has_naming_rules(text):
    """判断生效配置里是否有非空的命名规则。

    Args:
        text (str): ``--dump-config`` 输出。

    Returns:
        bool: 至少有一条命名规则时返回 True。
    """
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("readability-identifier-naming."):
            continue
        key, _, value = stripped.partition(":")
        value = value.strip().strip("'\"")
        if not value:
            continue
        if key.endswith(_RULE_SUFFIXES):
            return True
    return False


def _warn_silent_export(raw, dump_cache):
    """配置里有命名规则、但 clang-tidy 一条修复都没导出时告警。

    clang-tidy 对"只出现在被展开宏体里的标识符"会静默抑制命名诊断
    （S11 实测：``#define GET (v_count)`` 让成员 ``v_count`` 完全不报），
    此时导出为空**不代表**项目已合规。工具侧无法从 clang-tidy 的输出里
    还原被压制的诊断，只能把这条已知限制明确告诉用户，避免"已合规"的
    假阴性被当成判卷结论。

    Args:
        raw (list[RawFix]): 本次导出得到的全部替换。
        dump_cache (dict[str, str] | None): 目录到 ``--dump-config`` 原始
            文本的缓存；用来判断项目是否确实配置了命名规则。
    """
    if raw:
        return
    if not any(_has_naming_rules(text)
               for text in (dump_cache or {}).values()):
        return
    print("[cxx-standardize] warning: readability-identifier-naming rules "
          "are configured but clang-tidy exported 0 fix(es); identifiers "
          "referenced only from expanded macro bodies are silently "
          "suppressed by clang-tidy, so this does NOT prove the project is "
          "compliant (known limitation, see 改名功能设计说明.md)")


def _ensure_marker_absent(scope, read_original, marker):
    """确认标记前缀没有出现在任何作用域文件里。

    Args:
        scope (Scope): 作用域。
        read_original (callable): 原始内容读取器。
        marker (str): 标记前缀。

    Raises:
        StandardizeError: 源码里已经出现标记前缀。
    """
    needle = marker.encode("utf-8")
    for path in scope.files:
        if needle in read_original(path):
            raise StandardizeError(
                "marker prefix {0!r} already appears in {1}; refusing to "
                "rename".format(marker, scope.display(path)))


def _derive_configs(scope, tidy, database, work, swaps, workers=1,
                    cache=None, config_file=None):
    """按 TU 所在目录派生 clang-tidy 配置。

    Args:
        scope (Scope): 作用域。
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库目录。
        work (str): 工作目录。
        swaps (list[tuple[str, str, str]]): ``(kind, 旧前缀, 新前缀)``。
        workers (int): 并发数（线程）；每个线程执行一次 clang-tidy。
        cache (dict[str, str] | None): 目录到原始 dump 文本的缓存；只在
            一次运行内复用，避免每个 kind 轮次重复 dump。
        config_file (str | None): 显式 ``clang_tidy_config`` 路径；
            ``--dump-config`` 必须读取与普通流水线相同的规则文件。

    Returns:
        dict[str, str]: 目录到派生配置路径的映射。

    Raises:
        StandardizeError: 配置无法推导，或项目没有命名规则。
    """
    kinds = sorted(item[0] for item in swaps)
    by_dir = {}
    for tu in scope.tus:
        by_dir.setdefault(os.path.dirname(tu), tu)

    def load(item):
        directory, tu = item
        if cache is not None and directory in cache:
            return directory, cache[directory]
        text = derived.dump_config(tidy, database, tu,
                                   config_file=config_file)
        if cache is not None:
            cache[directory] = text
        return directory, text

    items = list(by_dir.items())
    if workers > 1 and len(items) > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            loaded = list(pool.map(load, items))
    else:
        loaded = [load(item) for item in items]

    configs = {}
    for directory, text in loaded:
        if not _has_naming_rules(text):
            raise StandardizeError(
                "no readability-identifier-naming rule is configured for "
                "{0}; add naming rules to .clang-tidy first".format(
                    scope.display(by_dir[directory])))
        if kinds:
            text = derived.patch_prefixes(text, kinds)
        configs[directory] = derived.write_config(
            text, work, "clang-tidy-{0:03d}.yaml".format(len(configs)))
    return configs


def _export_all(cfg, scope, tidy, database, configs, work):
    """并行导出全部 TU 的命名修复。

    Args:
        cfg (dict): 完整配置（并行度取自 ``jobs``）。
        scope (Scope): 作用域。
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库目录。
        configs (dict[str, str]): 目录到派生配置的映射。
        work (str): 工作目录。

    Returns:
        list[RawFix]: 全部替换。

    Raises:
        StandardizeError: 任一 TU 导出失败。
    """
    def export_tu(index, tu):
        """导出一个 TU。

        Args:
            index (int): TU 序号。
            tu (str): 翻译单元。

        Returns:
            list[RawFix]: 该 TU 的替换。
        """
        fixes_path = os.path.join(work, "fix-{0:04d}.yaml".format(index))
        return export.export_one(
            tidy, database, scope.header_filter,
            configs[os.path.dirname(tu)], tu, fixes_path)

    workers = max(1, int(cfg.get("jobs") or 1))
    fixes = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(export_tu, index, tu)
                   for index, tu in enumerate(scope.tus)]
        for future in as_completed(futures):
            fixes.extend(future.result())
    return fixes


_ARROW_ERROR_RE = re.compile(
    r"base operand of '->' is not a pointer")
_LVALUE_ERROR_RE = re.compile(
    r"lvalue required as left operand of assignment")
_INITIALIZER_ERROR_RE = re.compile(
    r"no match for 'operator='.*brace-enclosed initializer list")
_TOKEN_RE = re.compile(r"[A-Za-z_]\w*")

# 编译器修复轮数上限：一轮通常收敛几轮，上限只防"永远修不完"；某轮
# 一条都应用不了时提前失败，不会空转到上限。
MAX_REPAIR_ROUNDS = 50

# 初始化列表报错时向前找 ``= {`` 块首的最大行数；超过这个范围宁可不修。
_INITIALIZER_LOOKBACK = 60


def _token_at(line, column, before=False):
    """取错误位置上的标识符。

    ``line`` 是 UTF-8 字节行。只认不带访问/限定前缀的独立标识符：
    ``obj.Print->x`` 里的 ``Print`` 属于另一个对象的作用域，按计划终名
    盲目替换可能改错符号。``before`` 时还要求标识符紧邻 ``->``。

    Args:
        line (bytes): 编译器诊断里的源码行。
        column (int): 显示列号（1 起）。
        before (bool): True 表示列号落在 ``->`` 上，取它前面的标识符。

    Returns:
        str | None: 可安全修复的标识符；定不下来时为 None。
    """
    text = line.decode("utf-8", "replace")
    masked = strip_cpp_literals(text)
    best = None
    for match in _TOKEN_RE.finditer(masked):
        if masked[:match.start()].rstrip().endswith(("->", ".", "::")):
            continue
        # 显示列必须按**原文**前缀的字节数换算：掩码把注释/字面量里的每个
        # 字符换成单个空格，非 ASCII 字符的字节数被压缩，用掩码前缀的长度
        # 当偏移会少算字节，算出的列号与编译器报的列号对不上。
        start = verify.display_column(line, len(text[:match.start()].encode(
            "utf-8")))
        end = verify.display_column(line, len(text[:match.end()].encode(
            "utf-8")))
        if before:
            tail = masked[match.end():]
            stripped = tail.lstrip()
            if not stripped.startswith("->"):
                continue
            arrow = match.end() + len(tail) - len(stripped)
            if verify.display_column(
                    line, len(text[:arrow].encode("utf-8"))) != column:
                continue
            if end <= column:
                best = match.group(0)
            continue
        if start <= column < end:
            return match.group(0)
    return best


def _consequence_repairs(output, cfg, renames, scope,
                         content: dict[str, bytes] | None = None):
    """从"改名后仍能解析到别的同名声明"的报错里补修复。

    成员 ``Print`` 改名后，同名的枚举常量仍在作用域里，``Print->x`` 不会
    报"未声明"，而是报"base operand of '->' is not a pointer"；初始化列表
    里的成员还会让整个 ``operator=`` 失败。这类报错不带 ``did you mean``，
    但错误位置（或初始化块）里的旧名是确定的，可以按计划终名定点修复。

    Args:
        output (str): 编译器输出。
        cfg (dict): 完整配置。
        renames (dict[str, str]): 本轮旧名到终名的映射。
        scope (Scope | None): 改名作用域。
        content (dict[str, bytes] | None): 轮次内共享的文件内容缓存。

    Returns:
        list[tuple]: ``(文件, 行, 列, 旧名, 新名)`` 修复列表。
    """
    repairs = []
    bases = _repair_bases(cfg)
    for file, line_no, column, message, code in verify.iter_errors(output):
        if not (_ARROW_ERROR_RE.search(message)
                or _LVALUE_ERROR_RE.search(message)
                or _INITIALIZER_ERROR_RE.search(message)):
            continue
        if _ARROW_ERROR_RE.search(message):
            old = _token_at(code.encode("utf-8"), column, before=True)
            if old in renames and renames[old] != old:
                repairs.append((file, line_no, column, old, renames[old]))
            continue
        if _LVALUE_ERROR_RE.search(message):
            old = _token_at(code.encode("utf-8"), column)
            if old in renames and renames[old] != old:
                repairs.append((file, line_no, column, old, renames[old]))
            continue
        # 初始化列表：从报错的收尾大括号往前找块首，按计划替换块内的旧名。
        path = _resolve_repair_file(file, bases)
        if path is None:
            continue
        path = os.path.realpath(path)
        if scope is not None and not scope.contains(path):
            continue
        if content is not None and path in content:
            data = content[path]
        else:
            try:
                with open(path, "rb") as stream:
                    data = stream.read()
            except OSError:
                continue
            if content is not None:
                content[path] = data
        file_lines = data.split(b"\n")
        if line_no < 1 or line_no > len(file_lines):
            continue
        stop = line_no
        # 默认只在错误行自身里找旧名：旧实现的默认回退值是 ``stop - 60``，
        # 找不到 ``= {`` 时会把错误行之前最多 60 行的同名 token 一并按计划
        # 终名改写（可能改到另一个作用域的同名局部变量），同时又把错误行
        # 本身排除在替换范围外（单行初始化永远修不掉）。
        start = stop - 1
        found_header = False
        lower = max(0, stop - 1 - _INITIALIZER_LOOKBACK)
        for back in range(stop - 1, lower - 1, -1):
            # 只认 ``= {`` 这种初始化块开头；块里的每个 ``{...}`` 行也有
            # 大括号，按"最近的 {"回溯会停在块中间。
            masked_back = strip_cpp_literals(
                file_lines[back].decode("utf-8", "replace"))
            if re.search(r"=\s*\{", masked_back):
                start = back
                found_header = True
                break
        if not found_header:
            # 找不到块首时宁可不修（只扫错误行）：绝不按回退行数改写无关行。
            start = stop - 1
        for line_index in range(start, min(stop, len(file_lines))):
            raw = file_lines[line_index]
            text_line = raw.decode("utf-8", "replace")
            masked = strip_cpp_literals(text_line)
            for token in _TOKEN_RE.finditer(masked):
                old = token.group(0)
                if old not in renames or renames[old] == old:
                    continue
                if masked[:token.start()].rstrip().endswith(
                        ("->", ".", "::")):
                    # 限定/访问形式属于别的声明（如枚举常量），不在
                    # 初始化块里按成员终名改。
                    continue
                # 列号按原文前缀的字节数换算（掩码会压缩非 ASCII 字节）。
                offset = len(text_line[:token.start()].encode("utf-8"))
                column = verify.display_column(raw, offset)
                repairs.append((file, line_index + 1, column,
                                old, renames[old]))
    return repairs


def _repair_bases(cfg):
    """修复时用来解析编译器相对路径的候选根目录。

    编译器报的路径通常相对编译命令的工作目录（``make -C build`` 时就是
    ``build``），而工具进程的工作目录是工程根；两个都试。

    Args:
        cfg (dict): 完整配置。

    Returns:
        list[str]: 绝对路径候选。
    """
    root = os.path.abspath(cfg["root"])
    bases = [root]
    build = cfg.get("build_dir")
    if build:
        candidate = build if os.path.isabs(build) else os.path.join(root, build)
        candidate = os.path.abspath(candidate)
        if candidate not in bases:
            bases.append(candidate)
    return bases


def _resolve_repair_file(path, bases):
    """把编译器报的文件路径解析成绝对路径。

    Args:
        path (str): 编译器输出里的路径。
        bases (list[str]): 候选根目录。

    Returns:
        str | None: 存在的绝对路径；都不存在时返回 None。
    """
    if os.path.isabs(path):
        return path if os.path.exists(path) else None
    for base in bases:
        candidate = os.path.normpath(os.path.join(base, path))
        if os.path.exists(candidate):
            return candidate
    return None


def _read_cached(file, content):
    """读取文件字节；``content`` 提供轮次内缓存时复用。"""
    if content is not None and file in content:
        return content[file]
    try:
        with open(file, "rb") as stream:
            data = stream.read()
    except OSError as exc:
        raise StandardizeError(
            "cannot read {0}: {1}".format(file, exc))
    if content is not None:
        content[file] = data
    return data


def _repairs_by_file(repairs, scope, bases, skipped):
    """按 realpath 归并修复；同一文件的两种拼写只算一份。"""
    by_file = {}
    for file, line, column, old, new in repairs:
        resolved = _resolve_repair_file(file, bases or [os.getcwd()])
        if resolved is None:
            if skipped is not None:
                skipped.append((file, old, "unresolved"))
            continue
        resolved = os.path.realpath(resolved)
        if scope is not None and not scope.contains(resolved):
            if skipped is not None:
                skipped.append((resolved, old, "outside scope"))
            continue
        by_file.setdefault(resolved, []).append((line, column, old, new))
    return by_file


def _offsets_for_file(file, data, items, skipped):
    """把一行内的修复位置换算成字节偏移；多义时跳过并记录。"""
    starts = verify.line_starts(data)
    offsets = []
    for line, column, old, new in items:
        offset = verify.repair_offset(data, line, column, old, starts)
        if offset is None:
            # 行号/列号对不上（模板报错、同一行多次出现）时只接受
            # "这一行里恰好只有一处同名"；多义时宁可不改并报告，也不能
            # 按最近列盲改——改错同名 token 会破坏源码（实测会造出
            # 原本不存在的标识符）。
            candidates = verify.line_offsets(data, line, old, starts)
            if len(candidates) != 1:
                if skipped is not None:
                    skipped.append((file, old, "offset"))
                continue
            offsets.append((candidates[0], old, new))
            continue
        offsets.append((offset, old, new))
    return offsets


def _apply_offsets(data, offsets):
    """按偏移倒序应用替换，返回 ``(新内容, 实际应用条数)``。"""
    seen = set()
    applied = 0
    for offset, old, new in sorted(offsets, reverse=True):
        if (offset, old) in seen:
            continue
        seen.add((offset, old))
        data = (data[:offset] + new.encode("utf-8")
                + data[offset + len(old.encode("utf-8")):])
        applied += 1
    return data, applied


def _apply_repairs(repairs, originals, read_original, scope=None, bases=None,
                   skipped=None, content=None, written=None):
    """按编译器建议定点修复标识符。

    只修编译器明确指出、且与改名计划一致的名字；修复前先把文件的**原始**
    内容记进 ``originals``，写成功的文件记进 ``written``，失败时由调用方
    只回滚 ``written`` 里的文件。

    Args:
        repairs (list[tuple]): ``(文件, 行, 列, 旧名, 新名)``。
        originals (dict[str, bytes]): 回滚用的原始内容。
        read_original (callable): 原始内容读取器。
        scope (Scope | None): 改名作用域；给了就只修作用域内的文件。
        bases (list[str] | None): 解析相对路径的候选根目录。
        skipped (list | None): 收集跳过项 ``(文件, 旧名, 原因)``。
        content (dict[str, bytes] | None): 轮次内共享的文件内容缓存；
            ``_consequence_repairs`` 已读过的文件直接复用，避免一轮内
            对同一文件重复读盘和解码。
        written (set[str] | None): 收集实际写成功的文件，供失败回滚使用。

    Returns:
        int: 实际修改的标识符数量。

    Raises:
        StandardizeError: 定位不到旧名，或写文件失败。
    """
    by_file = _repairs_by_file(repairs, scope, bases, skipped)
    applied = 0
    for file, items in by_file.items():
        data = _read_cached(file, content)
        originals.setdefault(file, read_original(file))
        data, count = _apply_offsets(
            data, _offsets_for_file(file, data, items, skipped))
        applied += count
        try:
            staging.write_file_atomic(file, data, os.stat(file).st_mode)
        except OSError as exc:
            raise StandardizeError(
                "cannot repair {0}: {1}".format(file, exc))
        if written is not None:
            written.add(file)
    return applied


#: 各构建工具的"遇到错误尽量继续"开关。GNU make 系用 ``-k``；nmake 用
#: ``/K``。jom 按 Qt 文档是 nmake 的兼容克隆，命令行选项沿用 nmake 语法
#: （keep-going 为 ``/K``），因此同样追加 ``/K``。工具名比较前统一剥掉
#: Windows 的 ``.exe``/``.cmd``/``.bat`` 后缀。
_KEEP_GOING_FLAGS = {
    "make": "-k",
    "gmake": "-k",
    "mingw32-make": "-k",
    "nmake": "/K",
    "jom": "/K",
}
_TOOL_SUFFIXES = (".exe", ".cmd", ".bat")


def _keep_going(command):
    """修补轮用的编译命令：尽量一次收集全部编译错误。

    构建工具默认在第一个失败目标后不再启动新任务，一轮只能看到一小部分
    错误；加 keep-going 开关（make 系 ``-k``、nmake/jom ``/K``）先把全部
    错误收集齐，再一次性修补。

    Args:
        command (list[str]): 配置的编译命令。

    Returns:
        list[str]: 追加了 keep-going 开关的命令；未知工具或命令里已有该
        开关时原样返回。
    """
    if not command:
        return command
    tool = os.path.basename(command[0]).lower()
    for suffix in _TOOL_SUFFIXES:
        if tool.endswith(suffix):
            tool = tool[:-len(suffix)]
            break
    flag = _KEEP_GOING_FLAGS.get(tool)
    if flag is None:
        return command
    if any(item.lower() == flag.lower() for item in command[1:]):
        return command
    return command + [flag]


def _save_compile_log(cfg, output):
    """把编译判卷的完整输出写进暂存目录，便于定位失败。

    Args:
        cfg (dict): 完整配置。
        output (str): 编译器 stdout 与 stderr。

    Returns:
        str: 日志路径；写不出去时返回空串。
    """
    path = os.path.join(cfg["stage_dir"], "rename-compile.log")
    try:
        os.makedirs(cfg["stage_dir"], exist_ok=True)
        with open(path, "w", encoding="utf-8", errors="replace") as stream:
            stream.write(output)
    except OSError:
        return ""
    return path


def _format_rejected(rejected, limit=5):
    """把无法安全修复的候选压成一行可读预览。"""
    parts = []
    for file, line, old, reason in rejected[:limit]:
        parts.append("{0}:{1} {2}（{3}）".format(file, line, old, reason))
    if len(rejected) > limit:
        parts.append("…共 {0} 项".format(len(rejected)))
    return "; ".join(parts)


def _append_repair_log(cfg, lines):
    """把一轮修复的明细追加到 ``<stage>/rename-repairs.log``。

    编译判卷失败时，只看到"还剩多少错误"无法判断是解析不到建议、还是
    定位不到标识符、还是不在作用域内。把每轮接受的修复与跳过原因写下来，
    人工排查和"逐项给出未改原因"都靠它。

    Args:
        cfg (dict): 完整配置。
        lines (list[str]): 本轮要追加的文本行。

    Returns:
        str: 日志路径；写不出去时返回空串。
    """
    path = os.path.join(cfg["stage_dir"], "rename-repairs.log")
    try:
        os.makedirs(cfg["stage_dir"], exist_ok=True)
        with open(path, "a", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
    except OSError:
        return ""
    return path


def _report_round(cfg, repairs, applied, skipped, rejected, attempt):
    """记录并输出一轮修复明细。"""
    detail = ["== round {0}: repairs={1} applied={2} skipped={3}".format(
        attempt + 1, len(repairs), applied, len(skipped))]
    for file, line, column, old, new in repairs:
        detail.append("   {0}:{1}:{2} {3} -> {4}".format(
            file, line, column, old, new))
    for file, old, reason in skipped:
        detail.append("   SKIP {0} {1} ({2})".format(file, old, reason))
    for file, line, old, reason in rejected:
        detail.append("   REJECT {0}:{1} {2} ({3})".format(
            file, line, old, reason))
    log_path = _append_repair_log(cfg, detail)
    if not log_path:
        print("[cxx-standardize] warning: cannot write repair log under {0}"
              .format(cfg["stage_dir"]))
    print("[cxx-standardize] rename: repaired {0} identifier(s) reported "
          "by the compiler (round {1})".format(applied, attempt + 1))
    if rejected:
        print("[cxx-standardize] rename: {0} candidate(s) need manual "
              "attention: {1}".format(len(rejected),
                                      _format_rejected(rejected)))
    if skipped:
        preview = ", ".join(
            "{0}:{1}({2})".format(item[0], item[1], item[2])
            for item in skipped[:5])
        print("[cxx-standardize] rename: skipped {0} repair(s): {1}".format(
            len(skipped), preview))
    return log_path


def _compile_with_repairs(cfg, renames, callable_renames, member_renames,
                          finals, originals, read_original, scope,
                          written=None):
    """运行编译判卷，并用编译器建议修补改名计划的覆盖缺口。

    clang-tidy 的命名 fix-it 对少数用法没有补丁（例如成员函数里的隐式
    调用 ``is_active()``）。这类缺口编译器会明确报出来并给出建议名；只要
    建议与改名计划一致，就按行列号定点修复后重编。

    Args:
        cfg (dict): 完整配置。
        renames (dict[str, str]): 改名计划（全部 kind）。
        callable_renames (dict[str, str]): 函数/方法改名子集。
        member_renames (dict[str, str]): 成员/字段改名子集。
        finals (dict[str, set[str]]): 旧名到全部可能终名的映射。
        originals (dict[str, bytes]): 回滚用的原始内容。
        read_original (callable): 原始内容读取器。
        scope (Scope): 改名作用域（修复只写作用域内的文件）。
        written (set[str] | None): 收集实际写成功的文件，供失败回滚使用。

    Returns:
        tuple[str, int]: 编译命令与修复轮数。

    Raises:
        StandardizeError: 未配置编译命令、编译失败且无法定点修复，或修复
            轮数超限。
    """
    command = list(cfg.get("rename_compile") or [])
    if not command:
        raise StandardizeError(
            "rename_compile is not configured; --rename --apply refuses to "
            "write source without a compile gate")
    probe = _keep_going(command)
    for attempt in range(MAX_REPAIR_ROUNDS):
        result = run_command(probe, cwd=cfg["root"], env={"LC_ALL": "C"})
        if result.returncode == 0:
            final = run_command(command, cwd=cfg["root"], env={"LC_ALL": "C"})
            if final.returncode == 0:
                return " ".join(command), attempt
            result = final
        output = (result.stdout or "") + "\n" + (result.stderr or "")
        rejected = []
        content = {}
        repairs = verify.parse_repairs(output, renames, callable_renames,
                                       member_renames, finals, rejected)
        repairs.extend(_consequence_repairs(output, cfg, renames, scope,
                                           content))
        log_path = _save_compile_log(cfg, output)
        if not repairs:
            errors = [line.strip() for line in output.splitlines()
                      if "error:" in line]
            lines = errors or [line for line in output.strip().splitlines()
                               if line.strip()]
            tail = "\n".join("  " + line for line in lines[:20])
            raise StandardizeError(
                "compile gate failed (exit code {0}){1}:\n{2}".format(
                    result.returncode,
                    "" if not log_path else "; full log: " + log_path,
                    tail))
        skipped = []
        applied = _apply_repairs(repairs, originals, read_original, scope,
                                 bases=_repair_bases(cfg), skipped=skipped,
                                 content=content, written=written)
        repair_log = _report_round(
            cfg, repairs, applied, skipped, rejected, attempt)
        if applied == 0:
            detail = ("see " + repair_log if repair_log
                      else "repair log unavailable (stage_dir not writable)")
            raise StandardizeError(
                "compile gate cannot make progress: no repair could be "
                "applied in round {0}; {1}".format(attempt + 1, detail))
    # 最后一轮修补之后可能刚好收敛：再验一次，别把"最后一轮还能修"的情况
    # 当成失败。
    final = run_command(command, cwd=cfg["root"], env={"LC_ALL": "C"})
    if final.returncode == 0:
        return " ".join(command), MAX_REPAIR_ROUNDS
    output = (final.stdout or "") + "\n" + (final.stderr or "")
    log_path = _save_compile_log(cfg, output)
    raise StandardizeError(
        "compile gate still failing after {0} repair round(s){1}".format(
            MAX_REPAIR_ROUNDS,
            "" if not log_path else "; full log: " + log_path))


def _rename_diff_path(cfg):
    """返回改名 diff 的输出路径（固定与普通 diff 同目录）。"""
    return os.path.join(os.path.dirname(cfg["diff"]), "rename.diff")


def _display_diff(cfg, changes, read_original):
    """写出改名的统一 diff。

    单个文件的 diff 由 :func:`cxx_tools.standardize.diff.make_diff` 渲染：
    普通模式已经处理了 CRLF 与"文件末尾没有换行符"（``\\ No newline at
    end of file``）两种边界，两处共用同一实现，``rename.diff`` 才能被
    ``patch`` 正确应用、与真实 apply 结果一致。

    Args:
        cfg (dict): 完整配置。
        changes (dict[str, bytes]): 文件到新内容。
        read_original (callable): 原始内容读取器。

    Returns:
        str: diff 文件路径。

    Raises:
        ConfigError: 目标不是上一次的 diff，覆盖会破坏项目文件。
    """
    path = _rename_diff_path(cfg)
    # 与普通模式的 diff 写盘走同一份覆盖保护：rename.diff 也是工具输出，
    # 不能因为它是固定文件名就无条件截断同名的用户文件。
    diff_module.check_diff_target(path)
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    root = cfg["root"]
    chunks = []
    for file in sorted(changes):
        relative = os.path.relpath(file, root)
        old_text = read_original(file).decode("utf-8", "replace")
        new_text = changes[file].decode("utf-8", "replace")
        chunks.append(diff_module.make_diff(relative, old_text, new_text))
    with open(path, "w", encoding="utf-8", newline="") as stream:
        stream.write("".join(chunks))
    return path


def _print_scope(scope):
    """输出一次作用域摘要（TU 数与未覆盖文件）。"""
    print("[cxx-standardize] rename: translation units: {0}".format(
        len(scope.tus)))
    if scope.uncovered:
        # 措辞不能是"保持原样"：编译门禁失败后按编译器报错定点修复的目标
        # 不限于 TU 覆盖文件（离群 .cpp 也会被补改，H2S-06）。
        print("[cxx-standardize] rename: {0} source file(s) are not covered "
              "by any translation unit (compile-gate repairs may still "
              "patch them)".format(len(scope.uncovered)))
        for item in scope.uncovered[:20]:
            print("[cxx-standardize]   uncovered: {0}".format(item))
        if len(scope.uncovered) > 20:
            print("[cxx-standardize]   ... {0} more".format(
                len(scope.uncovered) - 20))


def _old_name_pattern(plan):
    """返回匹配计划里所有旧名的正则；没有改名时返回 ``None``。

    Args:
        plan (edits.Plan): 合并后的改名计划。

    Returns:
        re.Pattern: 旧名 token 的匹配式；计划为空时 ``None``。
    """
    names = set(plan.renames) | set(plan.member_renames)
    names |= set(plan.callable_renames)
    if not names:
        return None
    return re.compile(r"\b(?:{0})\b".format(
        "|".join(re.escape(name) for name in sorted(names))))


def _count_old_names(text, pattern):
    """统计代码文本里的旧名 token 数（注释与字面量不算）。

    Args:
        text (str): 文件文本。
        pattern (re.Pattern): ``_old_name_pattern`` 的结果。

    Returns:
        int: 命中次数。
    """
    return len(pattern.findall(strip_cpp_literals(text)))


def _uncovered_repair_hits(scope, plan, read_original):
    """统计未覆盖文件里仍含旧名的位置（dry-run 预览用）。

    ``--rename --apply`` 的编译门禁在编译失败后会按编译器报错定点修复，
    修复目标不限于 TU 覆盖文件：一个不在编译数据库里、但使用了将被改名
    符号的 .cpp 会在 apply 阶段被补改。dry-run 的 diff 只渲染导出计划，
    看不到这些改动，所以这里提前给出可能需要的修复次数提示。

    Args:
        scope (Scope): 改名作用域（``uncovered`` 是相对项目根的显示路径）。
        plan (edits.Plan): 合并后的改名计划。
        read_original (callable): 读取原始内容的函数。

    Returns:
        list[tuple[str, int]]: ``(显示路径, 旧名 token 命中数)``，按路径排序。
    """
    pattern = _old_name_pattern(plan)
    if pattern is None:
        return []
    hits = []
    for display in scope.uncovered:
        path = (display if os.path.isabs(display)
                else os.path.join(scope.root, display))
        try:
            data = read_original(path)
        except (OSError, KeyError):
            continue
        count = _count_old_names(data.decode("utf-8", "replace"), pattern)
        if count:
            hits.append((display, count))
    return sorted(hits)


def _plan_gap_hits(scope, plan, changes, read_original):
    """统计 TU 覆盖到的作用域文件里，计划改掉之后仍剩下的旧名。

    导出计划来自 clang-tidy 的 fix-it，它并不覆盖所有引用形状：本仓库
    singleproc 的 ``detail::Doorbell *`` 这种带限定名的声明就在计划外，
    dry-run 一句没提，直到 ``--apply`` 的编译门禁报
    ``expected type-specifier``。"未覆盖文件"那套提示只扫描
    ``scope.uncovered``，覆盖到的文件的缺口当时无人报告，于是 dry-run 给出
    了一个比实际乐观的承诺。

    这里对每个作用域文件取**计划渲染后**的文本（在 ``changes`` 里就用新
    内容，否则原样），再数旧名 token：注释与字符串已被
    ``strip_cpp_literals`` 剥掉，剩下的都是真代码。计数不为 0 就是计划缺口。

    Args:
        scope (Scope): 改名作用域。
        plan (edits.Plan): 合并后的改名计划。
        changes (dict): ``_render_changes`` 的结果（路径 → 新内容）。
        read_original (callable): 读取原始内容的函数。

    Returns:
        list[tuple[str, int]]: ``(显示路径, 计划没改掉的 token 数)``，按路径
        排序；未覆盖文件不在这里重复报告。
    """
    pattern = _old_name_pattern(plan)
    if pattern is None:
        return []
    skip = set()
    for display in scope.uncovered:
        path = (display if os.path.isabs(display)
                else os.path.join(scope.root, display))
        skip.add(scope_module.normalized(path))
    hits = []
    rendered = dict((scope_module.normalized(path), text)
                    for path, text in changes.items())
    for path in sorted(scope.files):
        if path in skip:
            continue
        data = rendered.get(path)
        if data is None:
            try:
                data = read_original(path)
            except (OSError, KeyError):
                continue
        count = _count_old_names(data.decode("utf-8", "replace"), pattern)
        if count:
            hits.append((scope.display(path), count))
    return sorted(hits)


def _print_plan_gap_hint(scope, plan, changes, read_original):
    """dry-run：报告覆盖文件里计划改不掉的旧名，避免 dry-run 过度承诺。

    Args:
        scope (Scope): 改名作用域。
        plan (edits.Plan): 合并后的改名计划。
        changes (dict): 计划渲染出的"文件 → 新内容"。
        read_original (callable): 读取原始内容的函数。
    """
    hits = _plan_gap_hits(scope, plan, changes, read_original)
    if not hits:
        return
    total = sum(count for _display, count in hits)
    print("[cxx-standardize] rename: {0} covered file(s) keep old name "
          "token(s) the plan does not cover ({1} occurrence(s)); the compile "
          "gate patches what it compiles, the rest needs a manual edit"
          .format(len(hits), total))
    for display, count in hits[:20]:
        print("[cxx-standardize]   not in plan: {0} ({1})".format(
            display, count))
    if len(hits) > 20:
        print("[cxx-standardize]   ... {0} more".format(len(hits) - 20))


def _print_uncovered_repair_hint(scope, plan, read_original):
    """dry-run：提示未覆盖文件在 apply 阶段可能被编译门禁补改。

    Args:
        scope (Scope): 改名作用域。
        plan (edits.Plan): 合并后的改名计划。
        read_original (callable): 读取原始内容的函数。
    """
    hits = _uncovered_repair_hits(scope, plan, read_original)
    if not hits:
        return
    total = sum(count for _display, count in hits)
    print("[cxx-standardize] rename: {0} uncovered file(s) still contain "
          "old name token(s) ({1} occurrence(s)); the compile gate may patch "
          "them after apply".format(len(hits), total))
    for display, count in hits[:20]:
        print("[cxx-standardize]   may require {0} repair edit(s) after "
              "apply: {1}".format(count, display))
    if len(hits) > 20:
        print("[cxx-standardize]   ... {0} more".format(len(hits) - 20))


def _print_issues(plan, kind=None):
    """输出被丢弃/跳过的符号与告警；``kind`` 为空时是总计划口径。"""
    label = "rename" if kind is None else "rename {0}".format(kind)
    if plan.generated:
        print("[cxx-standardize] {0}: dropped {1} fix(es) in generated "
              "files (moc/autogen/build)".format(label, plan.generated))
    if plan.underscore:
        print("[cxx-standardize] {0}: skipped {1} symbol(s) whose name "
              "starts with an underscore".format(label, plan.underscore))
    if plan.outside:
        print("[cxx-standardize] {0}: dropped {1} symbol(s) declared "
              "outside the configured paths".format(label, plan.outside))
    for warning in plan.warnings:
        print("[cxx-standardize] warning: {0}".format(warning))


def _print_pass(kind, plan, changes):
    """输出一个 kind 轮次的摘要。"""
    print("[cxx-standardize] rename {0}: {1} replacement(s) in {2} "
          "file(s)".format(kind, plan.total, len(changes)))
    _print_issues(plan, kind)


def _render_changes(plan, scope, read):
    """把计划渲染成"文件到新内容"的映射（只保留真正变化的文件）。"""
    targets = set(plan.edits)
    if plan.renames or plan.macro_renames:
        # 宏定义体与 #ifdef 里的标识符没有 fix-it，必须在所有作用域文件上
        # 做一遍预处理残留扫描。只按 ``plan.renames`` 判断会漏掉"同名歧义
        # 被移出 renames、只剩宏改名"的轮次：宏定义改了、其它文件里的使用
        # 点不改 = 半截改名（M5）。
        targets |= scope.files
    changes = {}
    for path in sorted(targets):
        current = read(path)
        rendered = edits.render(
            current, plan.edits.get(path, []), plan.renames,
            plan.callable_renames, plan.macro_renames)
        if rendered != current:
            changes[path] = rendered
    return changes


def _print_plan(scope, plan, changes):
    """输出改名计划摘要。

    Args:
        scope (Scope): 作用域。
        plan (Plan): 编辑计划。
        changes (dict[str, bytes]): 文件到新内容。
    """
    _print_scope(scope)
    counts = {}
    for group in plan.edits.values():
        for edit in group:
            kind = edit.kind or "unknown"
            counts[kind] = counts.get(kind, 0) + 1
    for kind in sorted(counts):
        print("[cxx-standardize] rename {0}: {1}".format(kind, counts[kind]))
    print("[cxx-standardize] rename replacements: {0} in {1} file(s)".format(
        plan.total, len(changes)))
    _print_issues(plan)


def _backup_path(cfg):
    """返回备份目录。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: 备份目录绝对路径。
    """
    return os.path.join(cfg["stage_dir"], "rename-backup")


def _save_backup(cfg, originals):
    """把即将改写的文件备份到磁盘。

    内存里已经持有原始内容，磁盘副本用于进程被强杀后的恢复与事后核对。

    Args:
        cfg (dict): 完整配置。
        originals (dict[str, bytes]): 文件到原始内容。

    Returns:
        dict: 备份清单 ``{文件: 备份路径}``。

    Raises:
        OSError: 备份写入失败。
    """
    backup = _backup_path(cfg)
    manifest_path = os.path.join(backup, "manifest.json")
    manifest = {}
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as stream:
                manifest = json.load(stream)
        except (OSError, ValueError):
            manifest = {}
    os.makedirs(backup, exist_ok=True)
    index = len(manifest)
    for path, data in sorted(originals.items()):
        if path in manifest:
            continue
        relative = os.path.relpath(path, cfg["root"])
        target = os.path.join(backup, "{0:04d}-{1}".format(
            index, os.path.basename(relative)))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as stream:
            stream.write(data)
        manifest[path] = target
        index += 1
    # 清单用"临时文件 + rename"落盘：进程被强杀时不会留下半截 JSON。
    mode = os.stat(manifest_path).st_mode if os.path.isfile(
        manifest_path) else 0o644
    staging.write_file_atomic(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"),
        mode)
    return manifest


def _write_changes(changes, read_original, written=None):
    """把渲染结果写回源码。

    Args:
        changes (dict[str, bytes]): 文件到新内容。
        read_original (callable): 原始内容读取器。
        written (set[str] | None): 收集**实际写成功**的文件；失败回滚只恢复
            这个集合里的文件。"检测到外部修改"的文件在写入前就失败，不能算
            写过——否则回滚会把用户并发编辑的内容覆盖回旧版本（H3）。

    Raises:
        StandardizeError: 文件在执行期间被外部改动，或写入失败。
    """
    for path, data in sorted(changes.items()):
        try:
            with open(path, "rb") as stream:
                current = stream.read()
        except OSError as exc:
            raise StandardizeError(
                "cannot read {0} before writing: {1}".format(path, exc))
        if current != read_original(path):
            raise StandardizeError(
                "{0} changed while renaming; aborting without writing".format(
                    path))
        try:
            staging.write_file_atomic(path, data, os.stat(path).st_mode)
        except OSError as exc:
            raise StandardizeError(
                "cannot write {0}: {1}".format(path, exc))
        if written is not None:
            written.add(path)


def _rebuild_after_rollback(cfg):
    """回滚后重新构建，把 moc/autogen 等生成文件恢复到与源码一致。

    判卷过程中的编译会按"改名后的头文件"重生成 moc；回滚只恢复源码，不恢复
    构建产物。不补一次构建的话，下一次导出会读到过期的生成文件并报错。

    Args:
        cfg (dict): 完整配置。
    """
    command = list(cfg.get("rename_compile") or [])
    if not command:
        return
    result = run_command(command, cwd=cfg["root"], env={"LC_ALL": "C"})
    if result.returncode != 0:
        print("[cxx-standardize] warning: rebuild after rollback failed; "
              "build artifacts may be stale")


def _restore(originals):
    """按原始内容回滚。

    Args:
        originals (dict[str, bytes]): 文件到原始内容。
    """
    for path, data in originals.items():
        try:
            with open(path, "wb") as stream:
                stream.write(data)
        except OSError as exc:
            print("[cxx-standardize] error: cannot restore {0}: {1}".format(
                path, exc))


def _prepare(cfg):
    """准备改名判卷所需的作用域与工具。

    Args:
        cfg (dict): 完整配置。

    Returns:
        tuple: ``(tidy, database, scope, swaps, pass_kinds)``。

    Raises:
        StandardizeError: 没有源文件、没有编译数据库或编译命令。
    """
    tidy = resolve_clang_tidy(cfg)
    candidates = discover.discover_files(cfg)
    if not candidates:
        raise StandardizeError("no source files found")
    compile_dir = prepare_compile_commands(cfg, candidates)
    if compile_dir is None:
        raise StandardizeError(
            "rename needs compile_commands.json: run cmake with "
            "CMAKE_EXPORT_COMPILE_COMMANDS=ON first")
    database = prepare_tidy_compile_commands(compile_dir)
    # clang-tidy 按"头文件被包含时的拼写"报路径；``-I`` 是相对路径时
    # --header-filter 匹配不到作用域，头文件里的声明就不会被修。
    database = database_module.absolutize(database)
    scope = scope_module.build_scope(cfg, candidates, database)
    swaps = sorted(
        cfg["rename_swaps"],
        key=lambda item: len(derived.marker_for(item[0])), reverse=True)
    pass_kinds = []
    for entry in cfg["rename_swaps"]:
        if entry[0] not in pass_kinds:
            pass_kinds.append(entry[0])
    return tidy, database, scope, swaps, pass_kinds


def _dry_run(cfg, scope, tidy, database, work, swaps, read_original,
             workers, dump_cache):
    """只导出并渲染 diff，不写源码。"""
    configs = _derive_configs(scope, tidy, database, work, swaps,
                              workers, dump_cache,
                              config_file=cfg.get("clang_tidy_config"))
    raw = _export_all(cfg, scope, tidy, database, configs, work)
    _warn_silent_export(raw, dump_cache)
    plan = edits.build_plan(raw, scope, read_original, swaps)
    changes = _render_changes(plan, scope, read_original)
    diff_path = _display_diff(cfg, changes, read_original)
    _print_plan(scope, plan, changes)
    _print_uncovered_repair_hint(scope, plan, read_original)
    _print_plan_gap_hint(scope, plan, changes, read_original)
    print("[cxx-standardize] rename diff: {0}".format(diff_path))
    if not changes:
        print("[cxx-standardize] rename: already compliant; nothing to do")
        return 0
    print("[cxx-standardize] rename: dry run; apply with "
          "cxx-standardize --rename --apply")
    return 1


def _apply_passes(cfg, scope, tidy, database, work, swaps, pass_kinds,
                  originals, skipped_names, workers, dump_cache, written=None):
    """按 kind 逐轮导出、应用并编译判卷。"""
    for kind in pass_kinds:
        pass_swaps = [item for item in swaps if item[0] == kind]
        configs = _derive_configs(scope, tidy, database, work, pass_swaps,
                                  workers, dump_cache,
                                  config_file=cfg.get("clang_tidy_config"))
        raw = _fixes_for_kind(
            _export_all(cfg, scope, tidy, database, configs, work), kind)
        if not raw:
            continue
        # 每一轮都从"当前磁盘内容"重新读：上一轮已经写入的改名与编译器
        # 修复都是这一轮的输入，偏移不能再用原始快照。
        current_read = _reader()
        plan = edits.build_plan(raw, scope, current_read, pass_swaps)
        skipped_names.update(plan.skipped_names)
        changes = _render_changes(plan, scope, current_read)
        if not changes:
            continue
        for path in sorted(changes):
            originals.setdefault(path, current_read(path))
        _save_backup(cfg, {path: originals[path] for path in changes})
        _write_changes(changes, current_read, written)
        _print_pass(kind, plan, changes)
        # 先编译：改过头文件后 build 目录里的 moc/autogen 是旧的，直接
        # 重检会把"生成文件过期"误报成源码错误。编译会重新生成。
        command, rounds = _compile_with_repairs(
            cfg, plan.renames, plan.callable_renames, plan.member_renames,
            plan.finals, originals, current_read, scope, written)
        print("[cxx-standardize] rename: {0} compile gate passed: {1}{2}"
              .format(kind, command, "" if rounds == 0
                      else " (after {0} repair round(s))".format(rounds)))


def _verify_apply(cfg, scope, tidy, database, work, swaps, skipped_names,
                  workers, dump_cache):
    """重检 0 违规并确认二次导出幂等。"""
    if skipped_names:
        print("[cxx-standardize] rename: {0} symbol(s) skipped by design "
              "(leading underscore); not counted as naming violations".format(
                  len(skipped_names)))
    verify.detect_clean(scope, tidy, database, skipped_names, workers,
                        cfg.get("clang_tidy_config"))
    print("[cxx-standardize] rename: naming violations: 0")
    fresh_read = _reader()
    configs = _derive_configs(scope, tidy, database, work, swaps,
                              workers, dump_cache,
                              config_file=cfg.get("clang_tidy_config"))
    again = edits.build_plan(
        _export_all(cfg, scope, tidy, database, configs, work),
        scope, fresh_read, swaps)
    if again.total:
        raise StandardizeError(
            "rename is not idempotent: a second export still produces "
            "{0} replacement(s)".format(again.total))
    print("[cxx-standardize] rename: idempotent: yes")


def _discover_fixes(cfg, scope, tidy, database, work, swaps, workers,
                    dump_cache):
    """导出一次全部 kind 的修复，用来确定 apply 的轮次集合。

    apply 要跑哪些 kind 不能只看 ``rename_swaps``：配置里其余命名规则也在
    判卷范围内（见 :func:`_pass_kinds`）。先按"全部声明 kind 打标记"的
    配置导出一次，从诊断消息里收集实际出现的 kind。

    Args:
        cfg (dict): 完整配置。
        scope (Scope): 改名作用域。
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库目录。
        work (str): 工作目录。
        swaps (list[tuple[str, str, str]]): ``(kind, 旧前缀, 新前缀)``。
        workers (int): 并发数。
        dump_cache (dict[str, str]): 目录到 ``--dump-config`` 文本的缓存。

    Returns:
        list[RawFix]: 全部替换（只用于收集 kind 与空导出告警）。
    """
    configs = _derive_configs(scope, tidy, database, work, swaps, workers,
                              dump_cache,
                              config_file=cfg.get("clang_tidy_config"))
    return _export_all(cfg, scope, tidy, database, configs, work)


def _apply_run(cfg, scope, tidy, database, work, swaps, pass_kinds,
               workers, dump_cache):
    """写源码、判卷并落盘；失败回滚本次实际写过的文件。"""
    originals = {}
    written = set()
    skipped_names = set()
    # 上一次失败留下的备份不再需要：本轮回滚用内存里的 originals，磁盘
    # 备份只服务于本轮被强杀后的恢复。
    shutil.rmtree(_backup_path(cfg), ignore_errors=True)
    _print_scope(scope)
    try:
        discovered = _discover_fixes(cfg, scope, tidy, database, work, swaps,
                                     workers, dump_cache)
        _warn_silent_export(discovered, dump_cache)
        kinds = _pass_kinds(pass_kinds, discovered)
        _apply_passes(cfg, scope, tidy, database, work, swaps, kinds,
                      originals, skipped_names, workers, dump_cache, written)
        if not originals:
            print("[cxx-standardize] rename: already compliant; nothing to do")
            return 0
        _verify_apply(cfg, scope, tidy, database, work, swaps, skipped_names,
                      workers, dump_cache)
    except BaseException:
        # 只回滚**本次真正写过**的文件。originals 里还包含"写之前检测到
        # 外部修改"而未写的文件，把它们写回旧内容会丢掉用户并发编辑。
        rollback = {path: originals[path] for path in written
                    if path in originals}
        _restore(rollback)
        print("[cxx-standardize] rename: rolled back {0} file(s)".format(
            len(rollback)))
        _rebuild_after_rollback(cfg)
        raise
    final = {}
    for path in originals:
        with open(path, "rb") as stream:
            final[path] = stream.read()
    _display_diff(cfg, final, lambda path: originals[path])
    shutil.rmtree(_backup_path(cfg), ignore_errors=True)
    print("[cxx-standardize] rename: applied {0} file(s)".format(
        len(originals)))
    return 0


def run(cfg, apply_mode):
    """执行改名模式。

    Args:
        cfg (dict): 完整配置。
        apply_mode (bool): True 表示写源码并判卷，False 表示只出 diff。

    Returns:
        int: 0 无改动/成功；1 只读模式发现改动；2 由调用方按异常处理。

    Raises:
        StandardizeError: 前置检查、导出、判卷或回滚失败。
    """
    tidy, database, scope, swaps, pass_kinds = _prepare(cfg)
    read_original = _reader()
    _ensure_marker_absent(scope, read_original, derived.MARKER)
    # 先校验 diff 输出目标：apply 模式最后才写 rename.diff，如果目标被同名
    # 用户文件占着，必须在动源码之前就失败，不能改完源码才报配置错误。
    diff_module.check_diff_target(_rename_diff_path(cfg))
    workers = max(1, int(cfg.get("jobs") or 1))
    dump_cache = {}
    work = tempfile.mkdtemp(prefix="cxx-rename-")
    try:
        if not apply_mode:
            return _dry_run(cfg, scope, tidy, database, work, swaps,
                            read_original, workers, dump_cache)
        return _apply_run(cfg, scope, tidy, database, work, swaps, pass_kinds,
                          workers, dump_cache)
    finally:
        shutil.rmtree(work, ignore_errors=True)
