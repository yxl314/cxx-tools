#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PMD CPD 重复块统计（Python 语料）。

调用 ``pmd cpd`` 扫描给定目录，按"跨模块 / 模块内"汇总重复块，并可把
相对路径版本的 CSV 落盘作为审查证据。

用法::

    python3 tools/dup_report.py --dir src --min-tokens 50
    python3 tools/dup_report.py --dir src --dir tests --min-tokens 80 --csv out.csv

退出码：0 统计完成；2 pmd 缺失或参数错误。pmd 需要 Java；缺失时本工具
不猜测结果，直接以 2 退出，避免把"没检查"当成"没有重复"。
"""

import argparse
import collections
import csv
import io
import os
import shutil
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def module_of(path):
    """把文件路径归到模块名（src/<module> 或 tests/<level>/<module>）。

    Args:
        path (str): 相对仓库根的路径。

    Returns:
        str: 模块名。
    """
    parts = path.replace("\\", "/").split("/")
    if len(parts) >= 3 and parts[0] == "src" and parts[1] == "cxx_tools":
        return parts[2]
    if len(parts) >= 3 and parts[0] == "tests":
        if parts[1] in ("unit", "integration", "smoke", "probes"):
            return "tests/" + parts[1] + "/" + (
                parts[2] if len(parts) > 3 else "root")
        if parts[1] == "support":
            return "tests/support/" + (
                parts[2] if len(parts) > 3 else "root")
        return "tests/" + parts[1]
    return "other"


class ToolUnavailable(RuntimeError):
    """必需的外部工具不可用（BLOCKED，不算通过）。"""

    blocked = True


def run_cpd(directories, minimum_tokens, cwd):
    """运行 pmd cpd 并返回 CSV 文本。

    Args:
        directories (list[str]): 相对 cwd 的目录。
        minimum_tokens (int): 最小重复 token 数。
        cwd (str): 运行目录（CSV 里的路径因此是相对路径）。

    Returns:
        str: CSV 文本。

    Raises:
        RuntimeError: 找不到 pmd 或 cpd 执行失败。
    """
    pmd = shutil.which("pmd")
    if pmd is None:
        raise ToolUnavailable("pmd 不在 PATH（CPD 统计需要 pmd + Java）")
    command = [pmd, "cpd", "-l", "python",
               "--minimum-tokens", str(minimum_tokens),
               "--skip-lexical-errors", "--format=csv"]
    for directory in directories:
        command.extend(["-d", directory])
    proc = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)
    # CPD 在"发现重复"时以 4 退出；这是统计成功，不是执行失败。
    if proc.returncode not in (0, 4):
        raise RuntimeError("pmd cpd 失败（rc=%d）：%s" % (
            proc.returncode, (proc.stderr or "").strip()[:500]))
    return proc.stdout


def parse_csv(text):
    """解析 CPD CSV。

    Args:
        text (str): CSV 文本。

    Returns:
        list[dict]: 每项含 tokens/lines/occurrences（list of (line, path)）。
    """
    blocks = []
    for row in csv.reader(io.StringIO(text)):
        if not row or row[0] == "lines":
            continue
        tokens, lines, occ = int(row[1]), int(row[0]), int(row[2])
        occurrences = [(int(row[3 + 2 * i]), row[4 + 2 * i])
                       for i in range(occ)]
        blocks.append({"tokens": tokens, "lines": lines,
                       "occurrences": occurrences})
    return blocks


def relativize(blocks, root):
    """把 CPD 输出里的绝对路径改成相对仓库根的路径。

    Args:
        blocks (list[dict]): ``parse_csv`` 的结果。
        root (str): 仓库根绝对路径。

    Returns:
        list[dict]: 就地修改后的同一列表。
    """
    prefix = root.rstrip(os.sep) + os.sep
    for block in blocks:
        block["occurrences"] = [
            (line, source.replace(prefix, "") if source.startswith(prefix)
             else os.path.relpath(source, root).replace(os.sep, "/"))
            for line, source in block["occurrences"]]
    return blocks


def summarize(blocks):
    """汇总跨模块/模块内重复。

    Args:
        blocks (list[dict]): ``parse_csv`` 的结果。

    Returns:
        dict: blocks/tokens 及模块对统计。
    """
    cross = [b for b in blocks
             if len({module_of(p) for _, p in b["occurrences"]}) > 1]
    intra = [b for b in blocks if b not in cross]
    pairs = collections.Counter()
    pair_tokens = collections.Counter()
    for block in cross:
        key = " + ".join(sorted({module_of(p)
                                 for _, p in block["occurrences"]}))
        pairs[key] += 1
        pair_tokens[key] += block["tokens"]
    return {
        "blocks": len(blocks),
        "tokens": sum(b["tokens"] for b in blocks),
        "cross_blocks": len(cross),
        "cross_tokens": sum(b["tokens"] for b in cross),
        "intra_blocks": len(intra),
        "intra_tokens": sum(b["tokens"] for b in intra),
        "pairs": [
            {"modules": key, "blocks": pairs[key],
             "tokens": pair_tokens[key]}
            for key in pair_tokens
        ],
    }


def write_csv(blocks, path):
    """把重复块写成带相对路径的 CSV 证据文件。

    Args:
        blocks (list[dict]): 重复块。
        path (str): 输出文件路径。

    Returns:
        None
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["lines", "tokens", "occurrences"])
        for block in sorted(blocks, key=lambda b: -b["tokens"]):
            row = [block["lines"], block["tokens"],
                   len(block["occurrences"])]
            for line, source in block["occurrences"]:
                row.extend([line, source])
            writer.writerow(row)


def main(argv=None):
    """命令行入口。

    Args:
        argv (list[str] | None): 参数列表；None 表示进程参数。

    Returns:
        int: 0 成功；2 pmd 缺失/参数错误。
    """
    parser = argparse.ArgumentParser(
        description="PMD CPD duplicate-block report for Python sources")
    parser.add_argument("--dir", action="append", default=None,
                        help="要扫描的目录（可重复，缺省 src）")
    parser.add_argument("--min-tokens", type=int, default=50,
                        help="最小重复 token 数（缺省 50）")
    parser.add_argument("--csv", default=None,
                        help="把相对路径 CSV 写到该文件")
    parser.add_argument("--top", type=int, default=12,
                        help="打印前 N 个跨模块组合（缺省 12）")
    args = parser.parse_args(argv)
    directories = args.dir or ["src"]
    for directory in directories:
        if not os.path.isdir(os.path.join(REPO_ROOT, directory)):
            sys.stderr.write("目录不存在：%s\n" % directory)
            return 2
    try:
        text = run_cpd(directories, args.min_tokens, REPO_ROOT)
    except RuntimeError as exc:
        sys.stderr.write("dup_report: %s\n" % exc)
        return 2
    blocks = relativize(parse_csv(text), REPO_ROOT)
    stats = summarize(blocks)
    print("dirs=%s min_tokens=%d blocks=%d tokens=%d" % (
        ",".join(directories), args.min_tokens,
        stats["blocks"], stats["tokens"]))
    print("cross-module: blocks=%d tokens=%d" % (
        stats["cross_blocks"], stats["cross_tokens"]))
    print("intra-module: blocks=%d tokens=%d" % (
        stats["intra_blocks"], stats["intra_tokens"]))
    for item in sorted(stats["pairs"], key=lambda p: -p["tokens"])[
            :args.top]:
        print("  %6d tok  %3d blocks  %s" % (
            item["tokens"], item["blocks"], item["modules"]))
    if args.csv:
        write_csv(blocks, os.path.join(REPO_ROOT, args.csv))
        print("csv: %s" % args.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
