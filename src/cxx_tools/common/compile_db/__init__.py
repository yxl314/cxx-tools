# -*- coding: utf-8 -*-
"""编译数据库（compile_commands.json）的公共实现。

audit 与 standardize 两个工具都要读写、校验、生成 compile_commands.json，
并判断它是否已经过期。这里集中两者真正通用的能力，按职责分成子模块：

* :mod:`.entries`：条目解析（``arguments``/``command``）、include 目录提取、
  latin-1 乱码检测；
* :mod:`.database`：数据库读写/查找与健全性校验（问题清单、修复建议）；
* :mod:`.make`：``make -n -B`` 干跑日志解析（严格/宽松两种条目口径）；
* :mod:`.generate`：生成编排（生成器序列执行器、cmake/qmake/bear/compiledb
  命令构造、``make -n -B`` 原生生成、make 工具名归一）；
* :mod:`.tidy`：clang-tidy 数据库清洗（GCC 私有参数、qmake PCH
  ``-include``）与 Windows MinGW 目标参数（audit/standardize 共用单实现）；
* :mod:`.staleness`：数据库新鲜度判断与过期提示。

本包不 import 任何工具代码，只依赖 ``common`` 内的 host/paths/process；工具
特有的编排（何时校验、何时生成、错误如何呈现、用哪个外部生成器）留在各
工具模块。

外部工具（compiledb 等）生成的数据库可能包含编码损坏的路径，或指向不存在
的文件/头文件目录。clang-tidy 拿到坏数据库时只会对每个文件重复报
"file not found"，排障方向容易被误导成"clang 版本不兼容"。因此使用数据库
之前先做健全性校验；校验失败时由 :func:`.make.parse_make_dry_run` /
:func:`.make.parse_make_compile_commands` 直接按 UTF-8 解析 ``make -n -B``
日志重新生成，不再经过外部工具的非 UTF-8 解码。

本包只做纯数据读写与解析，不主动执行命令：``make`` 由调用方运行后把输出
文本传进来（或经 :func:`.generate.generate_native_database` 注入的运行函数
执行），测试因此不需要真实构建。

本文件只导出公开 API；内部模块之间直接互相 import，不经过这里转发。
"""

from __future__ import annotations

from .constants import (CMAKE_EXPORT_ARGUMENT, DB_FILENAME,
                        MINGW_I686_TARGET, MINGW_X86_64_TARGET, PROBLEM_LIMIT,
                        SOURCE_SUFFIXES, TIDY_TARGET_ARGUMENT,
                        TRANSLATION_UNIT_SUFFIXES)
from .database import (DatabaseReport, database_path, database_source_files,
                       describe_db_problems, find_database, inspect_database,
                       load_database, load_entries, validate_database,
                       write_database)
from .entries import (entry_arguments, entry_directory, entry_include_dirs,
                      entry_is_encoding_damaged, looks_like_mojibake)
from .generate import (DatabaseGenerator, GenerationOutcome, GeneratorFailure,
                       NativeDatabase, StepOutcome, bear_command,
                       cmake_configure_command, compiledb_dry_run_command,
                       generate_native_database, make_tool_name,
                       qmake_configure_command, run_database_generators)
from .make import parse_make_compile_commands, parse_make_dry_run
from .staleness import (StaleInfo, check_staleness, find_stale_input,
                        format_staleness)
from .tidy import (clean_arguments, clean_database_entries, database_compiler,
                   is_gcc_only, is_mingw_compiler, is_pch_include,
                   mingw_target, mingw_toolchain_root, tidy_target_arguments)


__all__ = [
    # 常量
    "CMAKE_EXPORT_ARGUMENT",
    "DB_FILENAME",
    "MINGW_I686_TARGET",
    "MINGW_X86_64_TARGET",
    "PROBLEM_LIMIT",
    "SOURCE_SUFFIXES",
    "TIDY_TARGET_ARGUMENT",
    "TRANSLATION_UNIT_SUFFIXES",
    # 条目
    "entry_arguments",
    "entry_directory",
    "entry_include_dirs",
    "entry_is_encoding_damaged",
    "looks_like_mojibake",
    # 读写/校验
    "DatabaseReport",
    "database_path",
    "database_source_files",
    "describe_db_problems",
    "find_database",
    "inspect_database",
    "load_database",
    "load_entries",
    "validate_database",
    "write_database",
    # make -n 解析与生成编排
    "NativeDatabase",
    "generate_native_database",
    "make_tool_name",
    "parse_make_compile_commands",
    "parse_make_dry_run",
    # 生成器序列与命令构造
    "DatabaseGenerator",
    "GeneratorFailure",
    "GenerationOutcome",
    "StepOutcome",
    "bear_command",
    "cmake_configure_command",
    "compiledb_dry_run_command",
    "qmake_configure_command",
    "run_database_generators",
    # clang-tidy 清洗与目标参数
    "clean_arguments",
    "clean_database_entries",
    "database_compiler",
    "is_gcc_only",
    "is_mingw_compiler",
    "is_pch_include",
    "mingw_target",
    "mingw_toolchain_root",
    "tidy_target_arguments",
    # 新鲜度
    "StaleInfo",
    "check_staleness",
    "find_stale_input",
    "format_staleness",
]
