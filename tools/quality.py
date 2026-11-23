#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仓库自检门禁：重复度（dup）与架构依赖（arch）。

``dup`` 用 PMD CPD 与语义扫描对照 :data:`DUP_POLICY`；``arch`` 扫描
``src/tests`` 的 import 图与已删除的兼容壳清单。门禁失败时打印每项实际值，
不猜测、不静默跳过：pmd 缺失时 ``dup`` 以 3（BLOCKED）退出，不算通过。

用法::

    python3 tools/quality.py dup  [--json PATH]
    python3 tools/quality.py arch [--json PATH]

退出码：0 通过；1 有违规；2 用法错误；3 BLOCKED（dup 需要 pmd）。
"""

import argparse
import ast
import importlib.util
import json
import os
import sys
import sysconfig

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")

# 业务模块：彼此不得 import，只能依赖 common。
BUSINESS_MODULES = ("ci", "standardize", "audit", "pkg")
# tests 里允许的非标准库顶级模块：cxx_tools 自身、tests 包与仓库根 check.py。
TEST_ALLOWED_MODULES = ("cxx_tools", "tests", "check")

# ---------------------------------------------------------------- dup 策略
# 阈值是实测基线上的棘轮：按"当前实测 × 约 1.2~1.3"留少量余量，后续只允许
# 下降。不要原地留 5 倍余量（门禁形同虚设），也不要贴着实测值（改个测试就误红）。
# 实测与阈值记录见 docs/reports/duplication.md 第 9/10 节。src min=80 在评审
# 改进后实测为 0（删死代码/统一 Windows 拆分），阈值取 80 tok 留少量余量。
DUP_POLICY = {
    "src_min80_tokens": {"max": 80,
                         "desc": "src CPD min=80 总重复 token"},
    "src_cross_min30": {"max": 0,
                        "desc": "跨模块 src CPD min=30 token（allowlist 之外必须为 0）"},
    "tests_min50_tokens": {"max": 6200,
                           "desc": "tests CPD min=50 总重复 token"},
    "tests_min80_tokens": {"max": 1200,
                           "desc": "tests CPD min=80 总重复 token"},
    "src_cross_callables": {"max": 0,
                            "desc": "跨模块同构可调用体组数（allowlist 之外必须为 0）"},
}

# 允许保留的跨模块重复：登记模块对、token 上限与原因；观察值不超过上限即通过，
# 条数/模块对不匹配或额度不够即失败（只允许收紧，不允许偷偷放过）。
DUP_ALLOWLIST = [
    {"check": "src_cross_min30", "modules": "audit + common", "tokens": 45,
     "reason": "audit 配置解析与 common 配置字段读取的 30 token 级相邻实现"
               "（C14 已完成字段原语统一，残余为同文件内的短片段）"},
    {"check": "src_cross_min30", "modules": "ci + standardize", "tokens": 32,
     "reason": "两个包的入口薄壳与工作目录处理短片段"},
]

# 允许保留的跨模块同构可调用体：files 全部出现在同一组里即视为已登记。
SEMANTIC_ALLOWLIST = [
    {"files": ["src/cxx_tools/ci/__init__.py",
               "src/cxx_tools/standardize/__init__.py"],
     "reason": "入口分发薄壳：显式 main 便于测试替换 _main；当前节点数低于"
               "扫描下限，保留登记防回归"},
    {"files": ["src/cxx_tools/common/paths.py",
               "src/cxx_tools/standardize/compile_commands.py"],
     "reason": "C14 待评估：resolve 与 compile database 路径解析语义相邻但契约不同"},
    {"files": ["src/cxx_tools/common/config.py",
               "src/cxx_tools/standardize/config.py"],
     "reason": "standardize 配置校验仍抛 StandardizeError（运行期错误模型），"
               "与 common.config 的 boolean 同形但错误类型不同，待其错误模型统一"},
]

# 已删除的兼容壳/重复实现：出现即失败，防止"为了兼容"把旧导入路径加回来。
FORBIDDEN_MODULES = (
    "src/cxx_tools/audit/process.py",
    "src/cxx_tools/audit/paths.py",
    "src/cxx_tools/audit/host.py",
    "src/cxx_tools/ci/host.py",
    "src/cxx_tools/ci/fields.py",
    "src/cxx_tools/standardize/host.py",
    "src/cxx_tools/pkg/host.py",
    "src/cxx_tools/pkg/support/fs.py",
    "src/cxx_tools/pkg/support/command.py",
    "src/cxx_tools/pkg/support/toml_parser.py",
    "src/cxx_tools/audit/toml_parser.py",
    "src/cxx_tools/pkg/toml_parser.py",
)


def _load_tool(name):
    """按文件路径加载 ``tools/`` 下的工具模块。

    Args:
        name (str): 模块名（不含 ``.py``）。

    Returns:
        module: 已加载模块。
    """
    path = os.path.join(TOOLS_DIR, name + ".py")
    spec = importlib.util.spec_from_file_location("quality_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- dub 指标
def cpd_metrics(root=REPO_ROOT):
    """运行 CPD 并返回三档指标。

    Args:
        root (str): 仓库根目录。

    Returns:
        dict: 键为 ``src_min80`` / ``src_cross_min30`` / ``tests_min80``，
        值为 :func:`tools.dup_report.summarize` 的结果。

    Raises:
        RuntimeError: pmd 缺失或 CPD 执行失败。
    """
    dup = _load_tool("dup_report")
    result = {}
    for key, directories, minimum in (
            ("src_min80", ["src"], 80),
            ("src_cross_min30", ["src"], 30),
            ("tests_min50", ["tests"], 50),
            ("tests_min80", ["tests"], 80)):
        text = dup.run_cpd(directories, minimum, root)
        blocks = dup.relativize(dup.parse_csv(text), root)
        result[key] = dup.summarize(blocks)
    return result


def semantic_metrics(root=REPO_ROOT):
    """运行语义重复扫描（src 语料）。

    Args:
        root (str): 仓库根目录。

    Returns:
        dict: ``callables`` / ``cross_callables``（跨模块组）/ ``file_pairs``。
    """
    sem = _load_tool("semantic_dup")
    files = sem.python_files(["src"])
    callables = sem.scan_callables(files, 30)
    pairs = sem.scan_file_pairs(files, 20, 40, 0.20)
    cross = [item for item in callables if len(item["modules"]) > 1]
    return {"files": files, "callables": callables,
            "cross_callables": cross, "file_pairs": pairs}


def _allowlisted_cross_tokens(pairs):
    """按 allowlist 计算跨模块重复的已登记额度与未登记部分。

    Args:
        pairs (list[dict]): ``summarize()["pairs"]``。

    Returns:
        tuple[int, list[str]]: (未登记 token 数, 说明列表)。
    """
    allowed = {item["modules"]: item["tokens"] for item in DUP_ALLOWLIST
               if item["check"] == "src_cross_min30"}
    unallowed = 0
    notes = []
    for pair in pairs:
        modules = pair["modules"]
        limit = allowed.get(modules)
        if limit is None:
            unallowed += pair["tokens"]
            notes.append("{0} {1} tok（未登记）".format(modules, pair["tokens"]))
        elif pair["tokens"] > limit:
            unallowed += pair["tokens"] - limit
            notes.append("{0} {1} tok（登记上限 {2}）".format(
                modules, pair["tokens"], limit))
        else:
            notes.append("{0} {1} tok（已登记，上限 {2}）".format(
                modules, pair["tokens"], limit))
    return unallowed, notes


def _allowlisted_callable_groups(groups):
    """按 allowlist 划分跨模块同构可调用体组。

    Args:
        groups (list[dict]): ``semantic_metrics()["cross_callables"]``。

    Returns:
        tuple[list[list[dict]], list[list[dict]]]: (未登记组, 已登记组)。
    """
    allowed_files = [set(item["files"]) for item in SEMANTIC_ALLOWLIST]
    unallowed, allowed = [], []
    for group in groups:
        files = {entry["file"] for entry in group["entries"]}
        if any(files >= expected for expected in allowed_files):
            allowed.append(group)
        else:
            unallowed.append(group)
    return unallowed, allowed


def _group_label(group):
    """返回可调用体组的可读标签。"""
    return ", ".join(sorted({"{0}:{1}".format(entry["file"], entry["name"])
                             for entry in group["entries"]}))


def evaluate_dup(root=REPO_ROOT):
    """按策略评估重复度门禁。

    Args:
        root (str): 仓库根目录。

    Returns:
        dict: ``checks``（每项 name/ok/observed/limit/detail）与 ``metrics``。

    Raises:
        RuntimeError: pmd 缺失或 CPD 执行失败。
    """
    metrics = cpd_metrics(root)
    semantic = semantic_metrics(root)
    unallowed_tokens, cross_notes = _allowlisted_cross_tokens(
        metrics["src_cross_min30"]["pairs"])
    unallowed_groups, allowed_groups = _allowlisted_callable_groups(
        semantic["cross_callables"])
    checks = [
        {"name": "src_min80_tokens",
         "ok": metrics["src_min80"]["tokens"] <= DUP_POLICY["src_min80_tokens"]["max"],
         "observed": metrics["src_min80"]["tokens"],
         "limit": DUP_POLICY["src_min80_tokens"]["max"],
         "detail": "{0} 块".format(metrics["src_min80"]["blocks"])},
        {"name": "src_cross_min30",
         "ok": unallowed_tokens <= DUP_POLICY["src_cross_min30"]["max"],
         "observed": unallowed_tokens,
         "limit": DUP_POLICY["src_cross_min30"]["max"],
         "detail": "; ".join(cross_notes) or "无跨模块重复"},
        {"name": "tests_min50_tokens",
         "ok": metrics["tests_min50"]["tokens"] <= DUP_POLICY["tests_min50_tokens"]["max"],
         "observed": metrics["tests_min50"]["tokens"],
         "limit": DUP_POLICY["tests_min50_tokens"]["max"],
         "detail": "{0} 块".format(metrics["tests_min50"]["blocks"])},
        {"name": "tests_min80_tokens",
         "ok": metrics["tests_min80"]["tokens"] <= DUP_POLICY["tests_min80_tokens"]["max"],
         "observed": metrics["tests_min80"]["tokens"],
         "limit": DUP_POLICY["tests_min80_tokens"]["max"],
         "detail": "{0} 块".format(metrics["tests_min80"]["blocks"])},
        {"name": "src_cross_callables",
         "ok": len(unallowed_groups) <= DUP_POLICY["src_cross_callables"]["max"],
         "observed": len(unallowed_groups),
         "limit": DUP_POLICY["src_cross_callables"]["max"],
         "detail": "; ".join(_group_label(group) for group in unallowed_groups)
                   or "{0} 组已登记".format(len(allowed_groups))},
    ]
    return {"checks": checks, "metrics": metrics,
            "semantic": semantic, "allowed_groups": allowed_groups}


# ---------------------------------------------------------------- arch 实现
def _stdlib_modules():
    """返回标准库顶级模块名集合（3.8 兼容的回退实现）。"""
    names = set(getattr(sys, "stdlib_module_names", ()))
    if names:
        return names
    root = sysconfig.get_paths()["stdlib"]
    names = {name[:-3] for name in os.listdir(root) if name.endswith(".py")}
    names.update(sys.builtin_module_names)
    return names


def _python_files(root, base):
    """列出 ``base`` 下的 Python 文件（相对 root 的路径）。"""
    result = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(root, base)):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            if name.endswith(".py"):
                result.append(os.path.relpath(
                    os.path.join(dirpath, name), root))
    return result


def _package_parts(rel_path):
    """返回文件所在包路径（相对 src 的 parts），例如 ``cxx_tools/ci``。"""
    parts = rel_path.replace("\\", "/").split("/")
    if parts[0] != "src":
        return []
    return parts[1:-1]


def _module_of(rel_path):
    """返回 cxx_tools 下的模块名（common/ci/audit/standardize/pkg）。"""
    parts = rel_path.replace("\\", "/").split("/")
    if len(parts) >= 3 and parts[0] == "src" and parts[1] == "cxx_tools":
        return parts[2]
    return "other"


def _resolve_import(rel_path, module, level):
    """把 import 语句解析成绝对模块路径的 parts。

    Args:
        rel_path (str): 相对仓库根的源文件路径。
        module (str): ``ImportFrom.module``（绝对导入时为完整模块）。
        level (int): 相对导入层数；0 表示绝对导入。

    Returns:
        str: 以点分隔的绝对模块路径；相对导入越界时返回空串。
    """
    if level == 0:
        return module or ""
    package = _package_parts(rel_path)
    if not package:
        return ""
    keep = len(package) - (level - 1)
    if keep <= 0:
        return ""
    parts = package[:keep]
    if module:
        parts = parts + module.split(".")
    return ".".join(parts)


def _imports(rel_path, root=REPO_ROOT):
    """解析源文件的 import 语句。

    Args:
        rel_path (str): 相对仓库根的路径。
        root (str): 仓库根目录。

    Returns:
        list[tuple[str, int]]: (绝对模块路径, 行号)。
    """
    path = os.path.join(root, rel_path)
    try:
        tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    except SyntaxError:
        return []
    result = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                result.append((alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            result.append((_resolve_import(rel_path, node.module, node.level),
                           node.lineno))
    return [(name, line) for name, line in result if name]


def arch_metrics(root=REPO_ROOT):
    """扫描架构规则，返回违规列表。

    Args:
        root (str): 仓库根目录。

    Returns:
        list[dict]: 每项 ``file`` / ``line`` / ``rule`` / ``detail``。
    """
    stdlib = _stdlib_modules()
    violations = []
    for rel_path in _python_files(root, "src"):
        module = _module_of(rel_path)
        for name, line in _imports(rel_path, root):
            parts = name.split(".")
            top = parts[0]
            target = parts[1] if len(parts) > 1 and top == "cxx_tools" else ""
            if top != "cxx_tools" and top not in stdlib:
                violations.append(_violation(
                    rel_path, line, "third-party-import",
                    "src 只允许标准库与 cxx_tools 自身：{0}".format(name)))
            elif target:
                if module == "common" and target in BUSINESS_MODULES:
                    violations.append(_violation(
                        rel_path, line, "common-imports-business",
                        "common 不得 import 业务模块：{0}".format(name)))
                elif (module in BUSINESS_MODULES and target in BUSINESS_MODULES
                      and target != module):
                    violations.append(_violation(
                        rel_path, line, "business-cross-import",
                        "业务模块不得互相 import：{0}".format(name)))
    for rel_path in _python_files(root, "tests"):
        for name, line in _imports(rel_path, root):
            top = name.split(".")[0]
            if top in stdlib or top in TEST_ALLOWED_MODULES:
                continue
            violations.append(_violation(
                rel_path, line, "tests-third-party-import",
                "tests 只允许标准库、cxx_tools、tests 与仓库根 check：{0}".format(
                    name)))
    for rel_path in FORBIDDEN_MODULES:
        if os.path.exists(os.path.join(root, rel_path)):
            violations.append(_violation(
                rel_path, 1, "compat-shim-present",
                "已删除的兼容壳/重复实现不得重新加入：{0}".format(rel_path)))
    violations.extend(_unused_import_violations(root))
    return violations


def _noqa(lines, lineno):
    """返回该行是否带 noqa 标记。"""
    if not 1 <= lineno <= len(lines):
        return False
    return "noqa" in lines[lineno - 1]


def _exported_names(tree):
    """收集 ``__all__`` 中显式导出的名字。"""
    exported = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        targets = [target for target in node.targets
                   if isinstance(target, ast.Name) and target.id == "__all__"]
        if not targets:
            continue
        if isinstance(node.value, (ast.List, ast.Tuple)):
            for item in node.value.elts:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    exported.add(item.value)
    return exported


def _unused_import_violations(root):
    """扫描 ``src`` 的未使用导入。

    只检查 ``src``：tests 的导入大量用于测试夹具/条件导入，误报多；``__all__``
    中列出的名字视为已使用（包的公开导出），行尾 ``noqa`` 可显式豁免。

    Args:
        root (str): 仓库根目录。

    Returns:
        list[dict]: 违规记录（rule 为 ``unused-import``）。
    """
    violations = []
    for rel_path in _python_files(root, "src"):
        with open(os.path.join(root, rel_path), "rb") as stream:
            text = stream.read().decode("utf-8")
        tree = ast.parse(text, rel_path)
        lines = text.splitlines()
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        used |= _exported_names(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.asname or alias.name.split(".")[0]
                    if name in used or _noqa(lines, node.lineno):
                        continue
                    violations.append(_violation(
                        rel_path, node.lineno, "unused-import",
                        "导入未使用：{0}".format(alias.name)))
            elif isinstance(node, ast.ImportFrom):
                if node.module == "__future__":
                    continue
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    name = alias.asname or alias.name
                    if name in used or _noqa(lines, node.lineno):
                        continue
                    violations.append(_violation(
                        rel_path, node.lineno, "unused-import",
                        "导入未使用：{0}".format(alias.name)))
    return violations


def _violation(rel_path, line, rule, detail):
    """构造一条违规记录。"""
    return {"file": rel_path.replace("\\", "/"), "line": line,
            "rule": rule, "detail": detail}


# ---------------------------------------------------------------- 输出与 CLI
def _print_dup(report):
    """打印重复度门禁结果。"""
    for check in report["checks"]:
        status = "PASS" if check["ok"] else "FAIL"
        print("DUP-{0} {1}: {2} <= {3}（{4}）".format(
            status, check["name"], check["observed"], check["limit"],
            check["detail"]))


def _print_arch(violations):
    """打印架构门禁结果。"""
    if not violations:
        print("ARCH-PASS：import 图与兼容壳清单符合约定")
        return
    for item in violations:
        print("ARCH-FAIL {0}:{1} {2}: {3}".format(
            item["file"], item["line"], item["rule"], item["detail"]))


def _write_json(path, payload):
    """把结果写入 JSON 文件。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, default=str)
        stream.write("\n")


def cmd_dup(args):
    """执行 dup 门禁。"""
    try:
        report = evaluate_dup()
    except RuntimeError as exc:
        if getattr(exc, "blocked", False):
            print("GATE-BLOCKED dup: {0}".format(exc))
            return 3
        print("GATE-ERROR dup: {0}".format(exc))
        return 2
    _print_dup(report)
    if args.json:
        _write_json(args.json, {
            "checks": report["checks"],
            "metrics": report["metrics"],
        })
    return 0 if all(check["ok"] for check in report["checks"]) else 1


def cmd_arch(args):
    """执行 arch 门禁。"""
    violations = arch_metrics()
    _print_arch(violations)
    if args.json:
        _write_json(args.json, {"violations": violations})
    return 0 if not violations else 1


def build_parser():
    """构造命令行解析器。"""
    parser = argparse.ArgumentParser(
        prog="quality.py",
        description="Repository quality gate: duplication and architecture.")
    sub = parser.add_subparsers(dest="command", required=True)
    dup = sub.add_parser("dup", help="CPD + semantic duplication gate")
    dup.add_argument("--json", default=None, help="把结果写到该 JSON 文件")
    dup.set_defaults(func=cmd_dup)
    arch = sub.add_parser("arch", help="import graph and compat shim gate")
    arch.add_argument("--json", default=None, help="把结果写到该 JSON 文件")
    arch.set_defaults(func=cmd_arch)
    return parser


def main(argv=None):
    """命令行入口。

    Args:
        argv (list[str] | None): 参数列表；None 表示进程参数。

    Returns:
        int: 0 通过；1 有违规；2 用法错误；3 BLOCKED。
    """
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
