# -*- coding: utf-8 -*-
"""audit 模块的外部工具最小探针（表驱动，一行一个用例）。"""

from pathlib import Path
import sys

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.probe_factory import compiledb_argv, register, which_or_name

_LAMBDA_WHICH = which_or_name

SPECS = [
    {"name": "CmakeProbe", "test": "test_cmake_version", "needs": "cmake",
     "argv": lambda: ["cmake", "--version"],
     "doc": "cmake 能启动并返回版本。"},
    {"name": "QmakeProbe", "test": "test_qmake_version", "needs": "qmake",
     "argv": lambda: ["qmake", "--version"],
     "doc": "qmake 能启动并返回版本。"},
    {"name": "ClangTidyProbe", "test": "test_clang_tidy_version",
     "needs": "clang-tidy",
     "argv": lambda: ["clang-tidy", "--version"],
     "doc": "clang-tidy 能启动并返回版本。"},
    {"name": "ValgrindProbe", "test": "test_valgrind_version",
     "needs": "valgrind", "platform": "posix",
     "reason": "平台不适用: Valgrind 仅支持 POSIX",
     "argv": lambda: ["valgrind", "--version"],
     "doc": "valgrind 能启动并返回版本。"},
    {"name": "PmdProbe", "test": "test_pmd_version", "needs": "pmd",
     "argv": lambda: [_LAMBDA_WHICH("pmd"), "--version"],
     "doc": "pmd 能启动并返回版本（Windows .bat 走完整路径）。"},
    {"name": "CompiledbProbe", "test": "test_compiledb_boundary_starts",
     "any_of": ["compiledb", "bear"],
     "argv": compiledb_argv,
     "doc": "compiledb 或 bear 边界能启动。"},
]

register(globals(), SPECS)
