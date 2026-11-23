# -*- coding: utf-8 -*-
"""编译数据库相关的公共常量。

audit 与 standardize 共用这些名字：文件名、问题上限、源码/翻译单元后缀，
以及生成/清洗数据库时使用的固定参数。常量不依赖包内其它模块。
"""

# 编译数据库的标准文件名。
DB_FILENAME = "compile_commands.json"

# 单条数据库最多报多少个问题：坏数据库往往每条都坏，全部列出来会淹没终端。
PROBLEM_LIMIT = 5

# C/C++ 源文件后缀：两个工具的源码发现与编译数据库解析共用这份清单。
SOURCE_SUFFIXES = frozenset((
    ".c", ".cc", ".cpp", ".cxx",
    ".h", ".hh", ".hpp", ".hxx",
))

# clang-tidy 只处理翻译单元；头文件由包含它的翻译单元带入。
TRANSLATION_UNIT_SUFFIXES = frozenset((".c", ".cc", ".cpp", ".cxx"))

# 默认的 GNU 目标三元组：pip 装的 clang-tidy 是 MSVC 目标构建，Windows 上
# 混用 MinGW 的编译数据库时需要补一个 GNU 目标，让 clang 按 libstdc++ 解析
# （见 :func:`cxx_tools.common.compile_db.tidy_target_arguments`）。
MINGW_X86_64_TARGET = "x86_64-w64-windows-gnu"
MINGW_I686_TARGET = "i686-w64-windows-gnu"
TIDY_TARGET_ARGUMENT = "--extra-arg=--target=" + MINGW_X86_64_TARGET

# CMake 导出编译数据库所需的参数。
CMAKE_EXPORT_ARGUMENT = "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"
