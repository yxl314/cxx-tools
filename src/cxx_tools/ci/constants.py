# -*- coding: utf-8 -*-
"""配置键集合与模式枚举。"""


FRAMEWORKS = ("none", "ctest", "gtest", "qtest", "custom")
BUILD_SYSTEMS = ("cmake", "qmake")
BUILD_MODES = ("auto", "script", "command")
OUTPUT_BUILD_MODES = ("all", "warnings", "errors")
OUTPUT_TEST_MODES = ("all", "skipped", "failures")
TOOL_KEYS = frozenset(("cmake", "qmake", "make", "ctest"))
BUILD_KEYS = frozenset(("mode", "script", "command"))
OUTPUT_KEYS = frozenset(("build", "test", "dir"))
PROJECT_KEYS = frozenset(("root",))
TOP_KEYS = frozenset((
    "name", "project", "source_dir", "build_system", "build_dir",
    "jobs", "clean_paths", "configure_args", "build_args", "project_file",
    "env", "tools", "build", "output", "test", "test_project", "hooks",
))
TEST_KEYS = frozenset((
    "framework", "executables", "args", "commands", "cwd", "env",
))
TEST_PROJECT_KEYS = frozenset((
    "build_system", "source_dir", "build_dir", "project_file",
    "configure_args", "build_args", "clean_paths",
))
