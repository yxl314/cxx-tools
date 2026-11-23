#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""语义重复扫描：补 PMD CPD 抓不到的"改名重写"重复。

CPD 按 token 序列做文本克隆匹配；不同模块的同构实现（函数名、变量名、
错误文案都改过）会被漏掉。这里做两级归一化比对：

1. **文件对**：去掉注释/空行，把标识符、数字、字符串归一化后取 k-gram，
   计算"较短者包含率"（min-containment）；
2. **可调用体**：AST 归一化（标识符/属性名/常量归一）后取指纹，跨文件
   完全相同的实现按模块对聚合。

输出只用于审查与记录，不做门禁；门禁口径见 ``tools/dup_report.py`` 与
``docs/reports/duplication.md``。

用法::

    python3 tools/semantic_dup.py --dir src
    python3 tools/semantic_dup.py --dir src --json docs/reports/semantic-src.json

退出码：0 扫描完成；2 参数错误。
"""

import argparse
import ast
import hashlib
import io
import itertools
import json
import os
import re
import sys
import tokenize

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE_RE = re.compile(r"^src/cxx_tools/([^/]+)/")

_SKIP_TOKENS = (tokenize.COMMENT, tokenize.NL, tokenize.ENCODING,
                tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE)


def module_of(rel_path):
    """返回文件所属模块（src/<module>；tests 按 level/module）。

    Args:
        rel_path (str): 相对仓库根的路径。

    Returns:
        str: 模块名；不再 src 目录下时按 tests 规则或 "other"。
    """
    rel_path = rel_path.replace("\\", "/")
    match = MODULE_RE.match(rel_path)
    if match:
        return match.group(1)
    parts = rel_path.split("/")
    if len(parts) >= 3 and parts[0] == "tests":
        if parts[1] in ("unit", "integration", "smoke", "probes"):
            return "tests/" + parts[1] + "/" + (
                parts[2] if len(parts) > 3 else "root")
        if parts[1] == "support":
            return "tests/support/" + (
                parts[2] if len(parts) > 3 else "root")
        return "tests/" + parts[1]
    return "other"


def python_files(directories):
    """枚举目录下的 Python 文件（相对仓库根）。

    Args:
        directories (list[str]): 相对仓库根的目录。

    Returns:
        list[str]: 相对路径列表。
    """
    found = []
    for directory in directories:
        base = os.path.join(REPO_ROOT, directory)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
            for name in sorted(filenames):
                if name.endswith(".py"):
                    rel = os.path.relpath(
                        os.path.join(dirpath, name), REPO_ROOT)
                    # 统一成 /：仓库相对路径跨平台一致，allowlist/输出不受
                    # Windows 反斜杠影响。
                    found.append(rel.replace(os.sep, "/"))
    return sorted(found)


def normalized_tokens(path):
    """读取并归一化 token 流（标识符/数字/字符串折叠）。

    Args:
        path (str): 绝对或相对路径。

    Returns:
        list[str]: 归一化 token 列表；解析失败时为空。
    """
    try:
        with open(path, "rb") as stream:
            raw = stream.read()
        tokens = []
        for token in tokenize.tokenize(io.BytesIO(raw).readline):
            if token.type in _SKIP_TOKENS:
                continue
            if token.type == tokenize.NAME:
                tokens.append("ID")
            elif token.type == tokenize.NUMBER:
                tokens.append("NUM")
            elif token.type == tokenize.STRING:
                tokens.append("STR")
            else:
                tokens.append(token.string)
        return tokens
    except (OSError, tokenize.TokenError, SyntaxError):
        return []


def kgrams(tokens, size):
    """返回 token 流的 k-gram 集合。

    Args:
        tokens (list[str]): 归一化 token。
        size (int): gram 长度。

    Returns:
        set: 元组集合。
    """
    return {tuple(tokens[i:i + size])
            for i in range(len(tokens) - size + 1)}


def _is_stub_function(node):
    """判断函数是否只是占位/抽象钩子（不应算作重复实现）。

    只看"去掉 docstring 后只剩一条 Pass/Raise/Return None"的函数：这类函数
    是同构的接口占位，按重复计会让门禁随抽象层数量漂移。

    Args:
        node (ast.FunctionDef): 待判断的函数节点。

    Returns:
        bool: 是占位钩子时返回 True。
    """
    body = [stmt for stmt in node.body
            if not (isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str))]
    if len(body) != 1:
        return False
    stmt = body[0]
    if isinstance(stmt, (ast.Pass, ast.Raise)):
        return True
    if isinstance(stmt, ast.Return):
        if stmt.value is None:
            return True
        return (isinstance(stmt.value, ast.Constant)
                and stmt.value.value is None)
    return False


def callable_fingerprints(path):
    """返回归一化后的可调用体指纹。

    Args:
        path (str): 文件路径。

    Returns:
        list[tuple]: (函数名, 行号, 指纹, 归一化 AST 节点数)。
    """
    try:
        with open(path, "rb") as stream:
            tree = ast.parse(stream.read())
    except (OSError, SyntaxError, ValueError):
        return []

    class Normalizer(ast.NodeTransformer):
        """把标识符/属性名/常量类型抹平。"""

        def visit_Name(self, node):
            return ast.copy_location(
                ast.Name(id="ID", ctx=node.ctx), node)

        def visit_Attribute(self, node):
            node = self.generic_visit(node)
            return ast.copy_location(
                ast.Attribute(value=node.value, attr="ID", ctx=node.ctx),
                node)

        def visit_Constant(self, node):
            return ast.copy_location(
                ast.Constant(value=type(node.value).__name__), node)

        def visit_arg(self, node):
            node = self.generic_visit(node)
            node.arg = "A"
            return node

    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        wrapper = ast.Module(
            body=[ast.FunctionDef(name="F", args=node.args,
                                  body=node.body, decorator_list=[],
                                  returns=None)],
            type_ignores=[])
        try:
            normalized = Normalizer().visit(wrapper)
            dump = ast.dump(normalized)
        except (AttributeError, RecursionError):
            continue
        if _is_stub_function(node):
            continue
        # 长度用归一化 AST 节点数而不是 dump 字符串长度：后者随 Python 版本的
        # ast.dump 字段变化（如 type_params）而漂移，会让门禁结果跨版本不一致。
        size = sum(1 for _ in ast.walk(normalized))
        found.append((node.name, node.lineno,
                      hashlib.sha1(dump.encode("utf-8")).hexdigest()[:12],
                      size))
    return found


def scan_file_pairs(files, size, min_shared, min_containment):
    """扫描文件对相似度。

    Args:
        files (list[str]): 相对路径列表。
        size (int): k-gram 长度。
        min_shared (int): 共享 gram 下限。
        min_containment (float): 包含率下限（0~1）。

    Returns:
        list[dict]: 相似文件对。
    """
    grams = {}
    for rel in files:
        tokens = normalized_tokens(os.path.join(REPO_ROOT, rel))
        if tokens:
            grams[rel] = kgrams(tokens, size)
    pairs = []
    for (path_a, grams_a), (path_b, grams_b) in itertools.combinations(
            sorted(grams.items()), 2):
        shared = len(grams_a & grams_b)
        if shared < min_shared:
            continue
        containment = shared / float(min(len(grams_a), len(grams_b)))
        if containment < min_containment:
            continue
        pairs.append({
            "a": path_a, "b": path_b,
            "modules": sorted({module_of(path_a), module_of(path_b)}),
            "same_module": module_of(path_a) == module_of(path_b),
            "containment": round(containment, 4),
            "shared_grams": shared,
        })
    return sorted(pairs, key=lambda item: -item["containment"])


def scan_callables(files, min_dump_size):
    """扫描跨文件完全同构的可调用体。

    Args:
        files (list[str]): 相对路径列表。
        min_dump_size (int): 归一化 AST 节点数下限（过滤一行小函数）。

    Returns:
        list[dict]: 同构可调用体分组。
    """
    groups = {}
    for rel in files:
        for name, lineno, digest, size in callable_fingerprints(
                os.path.join(REPO_ROOT, rel)):
            if size < min_dump_size:
                continue
            groups.setdefault(digest, []).append(
                {"file": rel, "name": name, "line": lineno})
    result = []
    for digest, entries in groups.items():
        modules = sorted({module_of(entry["file"]) for entry in entries})
        if len(entries) < 2:
            continue
        result.append({"digest": digest, "modules": modules,
                       "count": len(entries), "entries": entries})
    return sorted(result, key=lambda item: -item["count"])


def main(argv=None):
    """命令行入口。

    Args:
        argv (list[str] | None): 参数列表。

    Returns:
        int: 0 成功；2 pmd 参数错误。
    """
    parser = argparse.ArgumentParser(
        description="Semantic duplicate scan (CPD-complementary)")
    parser.add_argument("--dir", action="append", default=None,
                        help="扫描目录（可重复，缺省 src）")
    parser.add_argument("--k", type=int, default=20,
                        help="k-gram 长度（缺省 20）")
    parser.add_argument("--min-shared", type=int, default=40,
                        help="文件对共享 gram 下限（缺省 40）")
    parser.add_argument("--min-containment", type=float, default=0.20,
                        help="文件对包含率下限（缺省 0.20）")
    parser.add_argument("--min-dump", type=int, default=30,
                        help="同构可调用体的归一化 AST 节点数下限（缺省 200）")
    parser.add_argument("--json", default=None,
                        help="把完整结果写到 JSON 文件")
    args = parser.parse_args(argv)
    if args.k <= 0 or args.min_shared <= 0:
        sys.stderr.write("参数必须为正数\n")
        return 2
    directories = args.dir or ["src"]
    files = python_files(directories)
    pairs = scan_file_pairs(files, args.k, args.min_shared,
                            args.min_containment)
    callables = scan_callables(files, args.min_dump)

    cross_pairs = [p for p in pairs if not p["same_module"]]
    intra_pairs = [p for p in pairs if p["same_module"]]
    cross_call = [c for c in callables if len(c["modules"]) > 1]
    print("files=%d dirs=%s k=%d" % (len(files), ",".join(directories), args.k))
    print("cross-module file pairs=%d, intra-module file pairs=%d, "
          "isomorphic callables=%d (cross-module %d)" % (
              len(cross_pairs), len(intra_pairs), len(callables),
              len(cross_call)))
    print("\n-- cross-module file pairs (top 15) --")
    for item in cross_pairs[:15]:
        print("  %5.1f%% shared=%-4d %s <-> %s" % (
            item["containment"] * 100, item["shared_grams"],
            item["a"], item["b"]))
    print("\n-- intra-module file pairs (top 10) --")
    for item in intra_pairs[:10]:
        print("  %5.1f%% shared=%-4d %s <-> %s" % (
            item["containment"] * 100, item["shared_grams"],
            item["a"], item["b"]))
    print("\n-- cross-module isomorphic callables (top 15) --")
    for item in cross_call[:15]:
        names = ", ".join("%s:%s" % (e["file"], e["name"])
                          for e in item["entries"])
        print("  %d occurrences  [%s]  %s" % (
            item["count"], " + ".join(item["modules"]), names))
    if args.json:
        path = os.path.join(REPO_ROOT, args.json)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as stream:
            json.dump({"files": len(files), "directories": directories,
                       "k": args.k, "file_pairs": pairs,
                       "callables": callables}, stream,
                      ensure_ascii=False, indent=1)
        print("\njson: %s" % args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
