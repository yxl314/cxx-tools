# -*- coding: utf-8 -*-
"""测试配置和独立测试工程配置解析。"""

import os

from cxx_tools.common.paths import is_within, resolve

from .constants import BUILD_SYSTEMS, FRAMEWORKS, TEST_KEYS, TEST_PROJECT_KEYS
from ..common.config import Reader, reject_jobs_args
from ..common.errors import ConfigError
from .project import checked_build_dir, resolve_project_file


def parse_test_project(data, root, main):
    """解析独立测试工程 [test_project]。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录。
        main (dict): 主项目已解析信息。

    Returns:
        dict | None: 测试工程配置；未配置时返回 None。

    Raises:
        ConfigError: 测试工程路径或构建配置非法。
    """
    root_reader = Reader(data, "config")
    if not root_reader.has("test_project"):
        return None
    value = root_reader.table("test_project")
    value.check_keys(TEST_PROJECT_KEYS)

    root_real = os.path.realpath(root)
    # 可选字符串空值统一按"未设置"处理，回退默认值。
    source_dir = value.string("source_dir", "tests")
    if not source_dir.strip():
        source_dir = "tests"
    source = resolve(root, source_dir)
    if not os.path.isdir(source):
        raise ConfigError(
            'test_project.source_dir is not a directory: {0}'.format(source))
    source_real = os.path.realpath(source)
    if not is_within(root_real, source_real):
        raise ConfigError(
            'test_project.source_dir must be inside project_root: {0}'.format(source))

    if value.has("build_system"):
        build_system = value.string("build_system", "")
        if build_system not in BUILD_SYSTEMS:
            raise ConfigError(
                "test_project.build_system must be 'cmake' or 'qmake'")
    else:
        build_system = main["build_system"]

    default_build = main["build"] + "-tests"
    build_dir = value.string("build_dir", default_build)
    if not build_dir.strip():
        build_dir = default_build
    build = checked_build_dir(
        build_dir,
        root, root_real, "test_project.build_dir",
        [(root_real, "project_root"), (source_real, "source_dir"),
         (main["build_real"], "main build dir"),
         (main["source_real"], "main source dir")])

    project_file = resolve_project_file(
        value, root, source, build_system)

    if value.has("build_args"):
        build_args = value.string_list("build_args", [])
        reject_jobs_args(build_args, "test_project.build_args")
    elif build_system == main["build_system"]:
        build_args = list(main["build_args"])
    else:
        build_args = []

    return {
        "source": source,
        "build": build,
        "build_system": build_system,
        "project_file": project_file,
        "configure_args": value.string_list("configure_args", []),
        "build_args": build_args,
        "clean_raw": [build] + value.string_list("clean_paths", []),
    }


def parse_test(data, root, build, test_project=None):
    """解析测试配置 [test]。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录。
        build (str): 主项目构建目录。
        test_project (dict | None): 已解析的独立测试工程；未配置时为 None。

    Returns:
        dict | None: 测试配置；未配置时返回 None。

    Raises:
        ConfigError: 测试框架或字段组合非法。
    """
    root_reader = Reader(data, "config")
    if not root_reader.has("test"):
        return None
    test = root_reader.table("test")
    test.check_keys(TEST_KEYS)
    if not test.has("framework"):
        raise ConfigError("test.framework is required")

    framework = test.string("framework", "")
    if framework not in FRAMEWORKS:
        raise ConfigError(
            'test.framework must be one of: {0}'.format(', '.join(FRAMEWORKS)))
    args = test.string_list("args", [])
    executables = test.string_list("executables", [])
    command_list = test.commands("commands")

    raw_cwd = test.string("cwd", "")
    cwd_explicit = bool(raw_cwd.strip())
    if cwd_explicit:
        cwd = resolve(root, raw_cwd)
    elif framework == "ctest":
        # ctest 在构建目录里找 CTestTestfile.cmake；独立测试工程用它的构建目录。
        cwd = test_project["build"] if test_project is not None else build
    else:
        cwd = root

    if framework in ("gtest", "qtest"):
        if not executables:
            raise ConfigError('test.executables is required for {0}'.format(framework))
        if command_list:
            raise ConfigError('test.commands is not valid for {0}'.format(framework))
    elif framework == "custom":
        if not command_list:
            raise ConfigError("test.commands is required for custom")
        if executables:
            raise ConfigError("test.executables is not valid for custom")
        if args:
            raise ConfigError(
                "test.args is not valid for custom; put arguments in commands")
    elif framework == "ctest":
        if executables or command_list:
            raise ConfigError(
                "test.executables/commands are not valid for ctest")
    elif framework == "none":
        if (executables or command_list or args or cwd_explicit
                or test.string_map("env")):
            raise ConfigError("test settings are not valid for framework=none")

    return {
        "framework": framework,
        "args": args,
        "executables": executables,
        "commands": command_list,
        "cwd": cwd,
        "cwd_explicit": cwd_explicit,
        "env": test.string_map("env"),
    }
