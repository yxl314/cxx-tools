# -*- coding: utf-8 -*-
"""主工程的构建系统、构建模式、工具和输出配置解析。

构建系统检测、入口文件解析与构建目录校验在 :mod:`cxx_tools.common.test_project`，
调用方直接使用那里的实现；本模块只保留主工程需要的读取逻辑。
"""

import os
from shutil import which

from cxx_tools.common.compile_db.generate import make_tool_name
from cxx_tools.common.paths import is_absolute_path, is_within_real, resolve

from ..common import host
from .constants import (BUILD_KEYS, BUILD_MODES, DEFAULT_BUILD_CONFIG,
                        OUTPUT_BUILD_MODES, OUTPUT_KEYS, OUTPUT_TEST_MODES,
                        TOOL_KEYS)
from ..common.config import Reader
from ..common.errors import ConfigError


# 构建系统检测与入口文件解析统一在 common.test_project，本模块不提供同名
# 转发别名；ci 内部与测试都直接使用 common.test_project 的实现。
__all__ = ["parse_build", "parse_tools", "parse_output"]

#: POSIX 默认 qmake 探测顺序。Ubuntu/Debian 系统 Qt6 只提供 ``qmake6``，
#: 没有 ``qmake``；与 Windows 候选链一样先到先得（CI2-7）。
POSIX_QMAKE_CANDIDATES = ("qmake", "qmake6", "qmake-qt5", "qmake5")

#: POSIX 默认 make 探测顺序（GNU make 部分是 ``gmake``）。
POSIX_MAKE_CANDIDATES = ("make", "gmake")


def _has_path_separator(command):
    """判断工具配置值是否含路径分隔符。

    Args:
        command (str): ``[tools]`` 的配置值。

    Returns:
        bool: 含平台路径分隔符时返回 True。
    """
    if os.sep in command:
        return True
    return os.altsep is not None and os.altsep in command


def _env_path(env):
    """返回环境变量表里的 PATH 值。

    Args:
        env (dict | None): 合并后的环境；None 表示使用当前进程 PATH。

    Returns:
        str | None: PATH 值；键不存在时返回 None（交给 ``which`` 用进程 PATH）。
    """
    if env is None:
        return None
    value = env.get("PATH")
    if value is not None:
        return value
    # Windows 的合并环境保留已有键名，实际键可能是 Path。
    for key, item in env.items():
        if key.casefold() == "path":
            return item
    return None


def _default_tool(candidates, posix_candidates, fallback, env):
    """按当前平台的候选链探测默认工具名。

    公共层 ``host.default_qmake/default_make`` 只探测进程 PATH；用户用
    ``[env] PATH`` 选择工具链时，探测必须发生在合并后的环境里，否则默认
    工具名与实际预检/执行用的 PATH 不一致。两个平台都按候选链探测：POSIX
    发行版（Ubuntu 26.04 的 Qt6）只有 ``qmake6`` 时不再开箱退 2（CI2-7）。

    Args:
        candidates (tuple[str, ...]): Windows 上按优先级探测的候选名。
        posix_candidates (tuple[str, ...]): POSIX 上的候选名。
        fallback (str): Windows 上都不存在时返回的名字。
        env (dict | None): 合并后的环境；None 表示探测进程 PATH。

    Returns:
        str: 工具名。
    """
    if host.is_windows():
        probe, missing = candidates, fallback
    else:
        probe, missing = posix_candidates, posix_candidates[0]
    search_path = _env_path(env)
    for name in probe:
        if which(name, path=search_path) is not None:
            return name
    return missing


def parse_tools(data, env=None):
    """解析 [tools] 工具路径。

    Args:
        data (dict): 根配置表。
        env (dict | None): 合并 ``[env]`` 后的环境；提供时默认 qmake/make
            的候选探测也使用它的 PATH（与预检/执行保持一致）。

    Returns:
        dict[str, str]: 工具名到命令或绝对路径的映射。

    Raises:
        ConfigError: ``[tools]`` 不是表、含未知键、值为空，或写了相对路径。
    """
    value = Reader(data, "config").table("tools")
    value.check_keys(TOOL_KEYS)
    result = {
        "cmake": "cmake",
        "qmake": _default_tool(
            host.WINDOWS_QMAKE_CANDIDATES, POSIX_QMAKE_CANDIDATES,
            host.WINDOWS_QMAKE_CANDIDATES[0], env),
        "make": _default_tool(
            host.WINDOWS_MAKE_CANDIDATES, POSIX_MAKE_CANDIDATES,
            "nmake", env),
        "ctest": "ctest",
    }
    for key in TOOL_KEYS:
        if value.has(key):
            # empty=False：纯空白的工具名同样按非法配置报错，而不是拖到预检
            # 才输出一条 "not found:   " 里只有空白的错误。
            command = value.string(key, "", empty=False)
            command = command.strip()
            # 执行阶段命令的 cwd 是构建目录，相对路径工具在预检（进程 cwd）
            # 与执行（build cwd）下解析到不同位置；配置只接受命令名或绝对
            # 路径，含路径分隔符的相对路径在加载期直接报错。
            if _has_path_separator(command) and not is_absolute_path(command):
                raise ConfigError(
                    'tools.{0} must be a command name or an absolute path: '
                    '{1}'.format(key, command))
            result[key] = command
    # 跨工具统一语义（R3C-4）：字面 ``make`` 在 Windows 上代表"平台默认
    # make"，audit/standardize 一直按此映射；ci/pkg 此前把显式 ``make`` 按
    # 字面执行，配置相同却跑不同工具（MinGW/MSVC 环境里 ``make`` 甚至不
    # 存在）。这里同样交给 :func:`make_tool_name` 归一化。
    result["make"] = make_tool_name(result["make"])
    return result


def parse_build(data, root):
    """解析 [build] 自定义构建模式与多配置生成器的构建配置。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录，用于解析脚本路径。

    Returns:
        dict: ``auto``、``script`` 或 ``command`` 构建配置；``auto`` 模式
            额外带 ``config``（多配置生成器使用的配置名，默认 Debug）与
            ``config_explicit``（用户是否显式配置）。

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
        return {
            "mode": "auto",
            "config": value.string(
                "config", DEFAULT_BUILD_CONFIG, empty=False).strip(),
            "config_explicit": value.has("config"),
        }
    if value.has("config"):
        # 自定义构建完全由 script/command 负责，配置名对 cxx-ci 没有意义。
        raise ConfigError(
            "build.config requires build.mode=auto; custom builds own their "
            "configuration")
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

    日志目录必须在项目根内（解析符号链接后仍在根内）：它是工具自己的产物
    目录，clean 的日志保留逻辑、项目级锁也都假定它属于项目。允许 ``..``/
    绝对路径写到根外会让日志落在项目之外、clean 语义失效（CI3-10）。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录，用于解析日志路径。

    Returns:
        dict: 构建模式、测试模式和日志目录。

    Raises:
        ConfigError: ``[output]`` 不是表、含未知键、取值非法，或日志目录
            越出项目根（含经符号链接越界）。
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
    log_dir = resolve(root, raw_dir)
    if not is_within_real(root, log_dir):
        # 越界的可能是配置写出的路径，也可能是它解析后的目标（目录符号链接
        # 穿透）。只打印未解析路径会让用户看不出真正写到哪，两个都给出来。
        resolved = os.path.realpath(log_dir)
        detail = "" if os.path.normcase(resolved) == os.path.normcase(
            os.path.abspath(log_dir)) else " (resolves to: {0})".format(resolved)
        raise ConfigError(
            "output.dir must be inside project root: {0}{1}".format(
                log_dir, detail))
    return {
        "build": build_mode,
        "test": test_mode,
        "dir": log_dir,
    }
