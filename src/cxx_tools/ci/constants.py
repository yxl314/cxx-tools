# -*- coding: utf-8 -*-
"""配置键集合、模式枚举与缺省值。"""


FRAMEWORKS = ("none", "ctest", "gtest", "qtest", "custom")
BUILD_SYSTEMS = ("cmake", "qmake")
BUILD_MODES = ("auto", "script", "command")
OUTPUT_BUILD_MODES = ("all", "warnings", "errors")
OUTPUT_TEST_MODES = ("all", "skipped", "failures")
TOOL_KEYS = frozenset(("cmake", "qmake", "make", "ctest"))
BUILD_KEYS = frozenset(("mode", "script", "command"))
OUTPUT_KEYS = frozenset(("build", "test", "dir"))
TOP_KEYS = frozenset((
    "name", "project_root", "source_dir", "build_system", "build_dir",
    "clean_paths", "configure_args", "build_args", "project_file",
    "env", "tools", "build", "output", "test", "test_project", "hooks",
))
TEST_KEYS = frozenset((
    "framework", "executables", "args", "commands", "cwd", "env",
))
TEST_PROJECT_KEYS = frozenset((
    "build_system", "source_dir", "build_dir", "project_file",
    "configure_args", "build_args", "clean_paths",
))


# 进程退出码约定（EXIT_INTERRUPTED / EXIT_COMMAND_MISSING）两个工具共用，
# 位于 common/exit_codes.py；这里只放 ci 自己的配置模式与缺省值。

# 未指定 --jobs 时的并行度。帮助文本也从这里取，避免"改默认值忘了改帮助"。
DEFAULT_JOBS = 4
