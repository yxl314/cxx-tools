# -*- coding: utf-8 -*-
"""测试配置和独立测试工程配置解析。"""

import os

from cxx_tools.common.paths import is_within, resolve

from .constants import BUILD_SYSTEMS, FRAMEWORKS, TEST_KEYS, TEST_PROJECT_KEYS
from ..common.errors import ConfigError
from ..common.config import (as_string, check_keys, commands, string_map,
                     reject_jobs_args, string, string_list)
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
    if "test_project" not in data:
        return None
    value = data["test_project"]
    if not isinstance(value, dict):
        raise ConfigError("config.test_project must be a table")
    check_keys(value, TEST_PROJECT_KEYS, "test_project")

    root_real = os.path.realpath(root)
    source = resolve(
        root, string(value, "source_dir", "tests", "test_project"))
    if not os.path.isdir(source):
        raise ConfigError(
            'test_project.source_dir is not a directory: {0}'.format(source))
    source_real = os.path.realpath(source)
    if not is_within(root_real, source_real):
        raise ConfigError(
            'test_project.source_dir must be inside project_root: {0}'.format(source))

    if "build_system" in value:
        build_system = as_string(
            value["build_system"], "test_project.build_system")
        if build_system not in BUILD_SYSTEMS:
            raise ConfigError(
                "test_project.build_system must be 'cmake' or 'qmake'")
    else:
        build_system = main["build_system"]

    default_build = main["build"] + "-tests"
    build = checked_build_dir(
        string(value, "build_dir", default_build, "test_project"),
        root, root_real, "test_project.build_dir",
        [(root_real, "project_root"), (source_real, "source_dir"),
         (main["build_real"], "main build dir"),
         (main["source_real"], "main source dir")])

    project_file = resolve_project_file(
        value, root, source, build_system, "test_project")

    if "build_args" in value:
        build_args = string_list(value, "build_args", [], "test_project")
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
        "configure_args": string_list(
            value, "configure_args", [], "test_project"),
        "build_args": build_args,
        "clean_raw": [build] + string_list(
            value, "clean_paths", [], "test_project"),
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
    if "test" not in data:
        return None
    test = data["test"]
    if not isinstance(test, dict):
        raise ConfigError("config.test must be a table")
    check_keys(test, TEST_KEYS, "test")
    if "framework" not in test:
        raise ConfigError("test.framework is required")

    framework = as_string(test["framework"], "test.framework")
    if framework not in FRAMEWORKS:
        raise ConfigError(
            'test.framework must be one of: {0}'.format(', '.join(FRAMEWORKS)))
    args = string_list(test, "args", [], "test")
    executables = string_list(test, "executables", [], "test")
    command_list = commands(test, "test")
    for index, item in enumerate(executables):
        if not item:
            raise ConfigError(
                'test.executables[{0}] must not be empty'.format(index))

    if "cwd" in test:
        raw_cwd = as_string(test["cwd"], "test.cwd")
        if not raw_cwd:
            raise ConfigError("test.cwd must not be empty")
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
        if executables or command_list or args:
            raise ConfigError("test settings are not valid for framework=none")

    return {
        "framework": framework,
        "args": args,
        "executables": executables,
        "commands": command_list,
        "cwd": cwd,
        "env": string_map(test, "env", "test"),
    }
