# -*- coding: utf-8 -*-
"""配置键集合与模式枚举。"""

BUILD_MODES = ("auto", "script", "command")
#: 多配置生成器（Visual Studio/Xcode/Ninja Multi-Config）未显式配置
#: ``[build].config`` 时使用的构建配置。
DEFAULT_BUILD_CONFIG = "Debug"
OUTPUT_BUILD_MODES = ("all", "warnings", "errors")
OUTPUT_TEST_MODES = ("all", "skipped", "failures")
SCRIPT_TIMEOUT_DEFAULT = 300
TOOL_KEYS = frozenset(("cmake", "qmake", "make", "ctest"))
BUILD_KEYS = frozenset(("mode", "script", "command", "config"))
OUTPUT_KEYS = frozenset(("build", "test", "dir"))
PROJECT_KEYS = frozenset(("root",))
GATE_KEYS = frozenset(("commands", "timeout_sec"))
TOP_KEYS = frozenset((
    "name", "project", "source_dir", "build_system", "build_dir",
    "jobs", "clean_paths", "configure_args", "build_args", "project_file",
    "env", "tools", "build", "output", "test", "test_project", "hooks",
    "gate",
))
TEST_KEYS = frozenset((
    "framework", "executables", "args", "commands", "cwd", "env",
))
