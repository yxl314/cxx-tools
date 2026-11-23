# -*- coding: utf-8 -*-
"""ci 模块的外部工具最小探针（表驱动，一行一个用例）。"""

from pathlib import Path
import sys

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.probe_factory import compiledb_argv, register

SPECS = [
    {"name": "ClangFormatProbe", "test": "test_boundary_start_returns_zero",
     "needs": "clang-format", "check": "code",
     "argv": lambda: ["clang-format", "--version"],
     "doc": "clang-format 边界能启动。"},
    {"name": "ClangTidyProbe", "test": "test_boundary_start_returns_zero",
     "needs": "clang-tidy", "check": "code",
     "argv": lambda: ["clang-tidy", "--version"],
     "doc": "clang-tidy 边界能启动。"},
    {"name": "CmakeProbe", "test": "test_boundary_start_returns_zero",
     "needs": "cmake", "check": "code",
     "argv": lambda: ["cmake", "--version"], "doc": "cmake 边界能启动。"},
    {"name": "CtestProbe", "test": "test_ctest_version_probe_returns_zero",
     "needs": "ctest", "check": "code",
     "argv": lambda: ["ctest", "--version"], "doc": "ctest 边界能启动。"},
    {"name": "MakeProbe", "test": "test_boundary_start_returns_zero",
     "needs": "make", "check": "code",
     "argv": lambda: ["make", "--version"], "doc": "make 边界能启动。"},
    {"name": "QmakeProbe", "test": "test_boundary_start_returns_zero",
     "needs": "qmake", "check": "code",
     "argv": lambda: ["qmake", "-v"], "doc": "qmake 边界能启动。"},
    {"name": "ShProbe", "test": "test_boundary_start_returns_zero",
     "needs": "sh", "check": "code",
     "argv": lambda: ["sh", "-c", "exit 0"], "doc": "sh 边界能启动。"},
    {"name": "CompiledbProbe", "test": "test_compiledb_boundary_starts",
     "any_of": ["compiledb", "bear"], "check": "code",
     "argv": compiledb_argv,
     "doc": "compiledb 或 bear 边界能启动。"},
]

register(globals(), SPECS)
