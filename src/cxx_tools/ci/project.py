# -*- coding: utf-8 -*-
"""项目构建系统、构建模式、工具和输出配置解析。"""

import glob
import os
import shutil

from cxx_tools.common.paths import is_within, resolve, same_path

from ..common import host
from .constants import (BUILD_KEYS, BUILD_MODES, OUTPUT_BUILD_MODES,
                        OUTPUT_KEYS, OUTPUT_TEST_MODES, TOOL_KEYS)
from ..common.config import Reader
from ..common.errors import ConfigError


def _pro_files(source):
    """返回目录下所有 .pro 文件。

    Args:
        source (str): 要扫描的源码目录。

    Returns:
        list[str]: 排序后的 ``.pro`` 文件路径。
    """
    return sorted(
        item for item in glob.glob(os.path.join(source, "*.pro"))
        if os.path.isfile(item))


def detect_build_system(source):
    """根据目录内容自动检测构建系统。

    Args:
        source (str): 源码目录。

    Returns:
        str: ``cmake`` 或 ``qmake``。

    Raises:
        ConfigError: 无法检测或同时存在两种入口。
    """
    pro_files = _pro_files(source)
    has_cmake = os.path.isfile(os.path.join(source, "CMakeLists.txt"))
    if has_cmake and pro_files:
        raise ConfigError(
            'both CMakeLists.txt and .pro found in {0}; set build_system'.format(source))
    if has_cmake:
        return "cmake"
    if pro_files:
        return "qmake"
    raise ConfigError(
        'cannot detect build system in {0}; set build_system'.format(source))


def _find_project_file(source):
    """查找目录下唯一的 .pro 文件。

    Args:
        source (str): 源码目录。

    Returns:
        str: ``.pro`` 文件路径。

    Raises:
        ConfigError: 没有 .pro 或存在多个 .pro。
    """
    candidates = _pro_files(source)
    if not candidates:
        raise ConfigError(
            'no .pro file found in source_dir {0}; set project_file'.format(source))
    if len(candidates) > 1:
        names = ", ".join(os.path.basename(item) for item in candidates)
        raise ConfigError(
            'multiple .pro files found; set project_file: {0}'.format(names))
    return candidates[0]


def resolve_project_file(table, root, source, build_system):
    """解析 CMake/qmake 的构建入口文件。

    Args:
        table (Reader): 当前配置表。
        root (str): 项目根目录。
        source (str): 源码目录。
        build_system (str): ``cmake`` 或 ``qmake``。

    Returns:
        str: 构建入口文件绝对路径。

    Raises:
        ConfigError: 入口文件缺失或配置为空。
    """
    if table.has("project_file"):
        raw = table.string("project_file", "")
        if not raw:
            raise ConfigError(
                '{0}.project_file must not be empty'.format(table.where))
        path = resolve(root, raw)
        if not os.path.isfile(path):
            raise ConfigError(
                '{0}.project_file not found: {1}'.format(table.where, path))
        name = os.path.basename(path).lower()
        if build_system == "cmake" and name != "cmakelists.txt":
            raise ConfigError(
                '{0}.project_file must be CMakeLists.txt for cmake, got: {1}'
                .format(table.where, path))
        if build_system == "qmake" and not name.endswith(".pro"):
            raise ConfigError(
                '{0}.project_file must be a .pro file for qmake, got: {1}'
                .format(table.where, path))
        return path
    if build_system == "cmake":
        path = os.path.join(source, "CMakeLists.txt")
        if not os.path.isfile(path):
            raise ConfigError(
                'CMakeLists.txt not found in source_dir: {0}'.format(source))
        return path
    return _find_project_file(source)


def checked_build_dir(raw_value, root, root_real, label, protected):
    """解析并校验构建目录，返回绝对路径。

    主项目和独立测试工程的构建目录共用同一套边界规则：必须在项目根内、
    不能等于受保护的目录，已存在的路径必须是目录。

    Args:
        raw_value (str): 配置中的构建目录，相对项目根解析。
        root (str): 项目根目录。
        root_real (str): 项目根目录的真实路径。
        label (str): 错误信息中的配置项名。
        protected (list[tuple[str, str]]): 不允许等于的 ``(真实路径, 说明)``。

    Returns:
        str: 构建目录绝对路径。

    Raises:
        ConfigError: 路径越界、等于受保护目录或已存在但不是目录。
    """
    build = resolve(root, raw_value)
    build_real = os.path.realpath(build)
    if not is_within(root_real, build_real):
        raise ConfigError(
            '{0} must be inside project_root: {1}'.format(label, build))
    for real, description in protected:
        if same_path(build_real, real):
            raise ConfigError(
                '{0} must not be {1}'.format(label, description))
    if os.path.lexists(build) and not os.path.isdir(build):
        raise ConfigError('{0} is not a directory: {1}'.format(label, build))
    return build


def _windows_qmake_alias(command):
    """把 Linux 名字的 qmake 映射到 Windows 上实际可用的名字。

    Windows 上 Qt5 的 qmake 叫 ``qmake-qt5``、Qt6 的叫 ``qmake``；配置里写
    Linux 常见的 ``qmake5``/``qmake6`` 时，只在名字不存在时按确定性表替换，
    命中打印一行提示。只映射裸命令名，显式绝对路径原样使用；POSIX 不启用。

    Args:
        command (str): ``[tools] qmake`` 的值。

    Returns:
        str: 实际使用的命令名。
    """
    if not host.is_windows() or os.path.basename(command) != command:
        return command
    base = command.lower()
    if base.endswith(".exe"):
        base = base[:-len(".exe")]
    aliases = host.WINDOWS_QMAKE_ALIASES.get(base, ())
    if not aliases or shutil.which(command) is not None:
        return command
    for candidate in aliases:
        if shutil.which(candidate) is not None:
            print("[cxx-ci] {0} not found; using {1} (Windows alias)".format(
                command, candidate))
            return candidate
    return command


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
            if key == "qmake":
                command = _windows_qmake_alias(command)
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
