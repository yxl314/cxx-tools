# -*- coding: utf-8 -*-
"""Python 3.8 兼容性的静态护栏。

运行测试的解释器可能比 3.8 新（例如 3.14），语法/注解在旧的 3.8 上能否
加载只能静态检查。这里把检查固化进测试，避免以后新增代码时悄悄把基线拉高。
"""

import ast
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

REPO_ROOT = Path(PROJECT_ROOT)

# 3.9+ 才支持的可下标内置类型：在 3.8 上求值注解会 TypeError。
_BUILTIN_GENERICS = frozenset(
    ("list", "dict", "tuple", "set", "frozenset", "type"))


def _python_files():
    """返回需要检查的 Python 文件（src 与 tests）。"""
    files = list((REPO_ROOT / "src").rglob("*.py"))
    files.extend((REPO_ROOT / "tests").rglob("*.py"))
    return sorted(files)


def _has_future_annotations(tree):
    """判断模块是否有 ``from __future__ import annotations``。"""
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            if any(alias.name == "annotations" for alias in node.names):
                return True
    return False


def _risky_annotation(node):
    """判断注解表达式是否只在 3.9+/3.10+ 下可求值。"""
    for sub in ast.walk(node):
        if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
            return True
        if (isinstance(sub, ast.Subscript)
                and isinstance(sub.value, ast.Name)
                and sub.value.id in _BUILTIN_GENERICS):
            return True
    return False


def _annotations_of(node):
    """取出函数/赋值节点的注解表达式列表。"""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        args = list(node.args.args) + list(node.args.kwonlyargs)
        args.extend(item for item in (node.args.vararg, node.args.kwarg)
                    if item is not None)
        result = [item.annotation for item in args
                  if item.annotation is not None]
        if node.returns is not None:
            result.append(node.returns)
        return result
    if isinstance(node, ast.AnnAssign):
        return [node.annotation]
    return []


class TestPython38Compatibility(unittest.TestCase):
    """仓库代码应能在 Python 3.8 上解析与导入。"""

    def test_all_python_files_parse_with_38_grammar(self):
        for path in _python_files():
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                source = path.read_text(encoding="utf-8")
                ast.parse(source, filename=str(path),
                          feature_version=(3, 8))

    def test_no_tomllib_import(self):
        # tomllib 是 Python 3.11+ 标准库；配置解析必须走内置 common.toml。
        for path in _python_files():
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            imported = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif (isinstance(node, ast.ImportFrom)
                      and node.module is not None):
                    imported.append(node.module)
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                self.assertFalse(
                    [name for name in imported
                     if name.split(".")[0] == "tomllib"])

    def test_risky_annotations_are_lazy(self):
        """PEP 585/604 注解必须配合 future import，否则 3.8 导入会崩。"""
        for path in _python_files():
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            if _has_future_annotations(tree):
                continue
            for node in ast.walk(tree):
                for annotation in _annotations_of(node):
                    if _risky_annotation(annotation):
                        self.fail(
                            "{0}:{1} 使用 3.9+ 注解但缺少 "
                            "'from __future__ import annotations'".format(
                                path.relative_to(REPO_ROOT), node.lineno))


if __name__ == "__main__":
    unittest.main()
