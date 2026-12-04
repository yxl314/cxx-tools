# -*- coding: utf-8 -*-
"""主工程的构建系统、构建模式、工具和输出配置解析。

构建系统检测、入口文件解析与构建目录校验在 :mod:`cxx_tools.common.test_project`，
调用方直接使用那里的实现；本模块只保留主工程需要的读取逻辑。
"""

import os

from cxx_tools.common.paths import resolve

from ..common import host
from .constants import (BUILD_KEYS, BUILD_MODES, OUTPUT_BUILD_MODES,
                        OUTPUT_KEYS, OUTPUT_TEST_MODES, TOOL_KEYS)
from ..common.config import Reader
from ..common.errors import ConfigError


# 构建系统检测与入口文件解析统一在 common.test_project，本模块不提供同名
# 转发别名；ci 内部与测试都直接使用 common.test_project 的实现。
__all__ = ["parse_build", "parse_tools", "parse_output"]


def parse_tools(data):
    """解析 [tools] 工具路径。

    Args:
        data (dict): 根配置表。

    Returns:
        dict[str, str]: 工具名到命令或绝对路径的映射。

    Raises:
        ConfigError: ``[tools]`` 不是表、含未知键或值为空。
    """
    value = Reader(data, "config").table("tools")
    value.check_keys(TOOL_KEYS)
    result = {
        "cmake": "cmake",
        "qmake": host.default_qmake(),
        "make": host.default_make(),
        "ctest": "ctest",
    }
    for key in TOOL_KEYS:
        if value.has(key):
            command = value.string(key, "")
            if not command:
                raise ConfigError('tools.{0} must not be empty'.format(key))
            result[key] = command
    return result


def parse_build(data, root):
    """解析 [build] 自定义构建模式。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录，用于解析脚本路径。

    Returns:
        dict: ``auto``、``script`` 或 ``command`` 构建配置。

    Raises:
        ConfigError: 模式、脚本或命令配置非法。
    """
    value = Reader(data, "config").table("build")
    value.check_keys(BUILD_KEYS)
    mode = value.string("mode", "auto")
    if mode not in BUILD_MODES:
        raise ConfigError(
            'build.mode must be one of: {0}'.format(', '.join(BUILD_MODES)))
    has_script = value.has("script")
    has_command = value.has("command")
    if mode == "auto":
        if has_script or has_command:
            raise ConfigError(
                "build.script/command require build.mode=script or command")
        return {"mode": "auto"}
    if mode == "script":
        if has_command:
            raise ConfigError("build.script and build.command are mutually exclusive")
        if not has_script:
            raise ConfigError("build.mode=script requires build.script")
        raw_script = value.string("script", "")
        if not raw_script:
            raise ConfigError("build.script must not be empty")
        script = resolve(root, raw_script)
        if not os.path.isfile(script):
            raise ConfigError('build.script not found: {0}'.format(script))
        if not host.is_executable(script):
            raise ConfigError('build.script is not executable: {0}'.format(script))
        return {"mode": "script", "script": script}
    if has_script:
        raise ConfigError("build.script and build.command are mutually exclusive")
    if not has_command:
        raise ConfigError("build.mode=command requires build.command")
    return {"mode": "command", "command": value.command("command")}


def parse_output(data, root):
    """解析 [output] 输出过滤和日志配置。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录，用于解析日志路径。

    Returns:
        dict: 构建模式、测试模式和日志目录。

    Raises:
        ConfigError: ``[output]`` 不是表、含未知键或取值非法。
    """
    value = Reader(data, "config").table("output")
    value.check_keys(OUTPUT_KEYS)
    build_mode = value.string("build", "all")
    if build_mode not in OUTPUT_BUILD_MODES:
        raise ConfigError(
            'output.build must be one of: {0}'.format(', '.join(OUTPUT_BUILD_MODES)))
    test_mode = value.string("test", "all")
    if test_mode not in OUTPUT_TEST_MODES:
        raise ConfigError(
            'output.test must be one of: {0}'.format(', '.join(OUTPUT_TEST_MODES)))
    raw_dir = value.string("dir", "ci-logs")
    if not raw_dir.strip():
        raw_dir = "ci-logs"
    return {
        "build": build_mode,
        "test": test_mode,
        "dir": resolve(root, raw_dir),
    }
