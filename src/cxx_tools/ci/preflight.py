# -*- coding: utf-8 -*-
"""配置预检和 dry-run 计划输出。

预检除了问每个阶段"需要哪些外部工具"，还校验输出目录、显式 test.cwd、
gate/hook/自定义构建与测试命令的 argv，以及 NMake 生成器所需的 MSVC 环境；
dry-run 问每个阶段"将要执行什么"。阶段自己回答（:func:`tools_for_stage` /
:func:`describe_stage`），这里只消费结果，不执行命令、不产生副作用。
"""

import os
from shutil import which

from ..common import host
from ..common.test_config import DIRECT_TEST_FRAMEWORKS
from ..common.errors import ConfigError
from ..common.preflight import require_tool, tool_base_name
from cxx_tools.common.paths import (display_path, is_absolute_path,
                                    is_within)
from . import generator as generator_info
from .command import display_command, executable_suffix_candidate
from .stages import (STAGE_NAMES, _clean_invalidates_cache, run_stage,
                     skip_reason, tools_for_stage)
from .steps import command_executable


def _search_path(env):
    """返回环境变量表里的 PATH 值（Windows 键名大小写不敏感）。

    Args:
        env (dict | None): 合并后的环境。

    Returns:
        str | None: PATH 值；无法确定时返回 None（交给 ``which`` 用进程 PATH）。
    """
    if env is None:
        return None
    for name, value in env.items():
        if str(name).casefold() == "path":
            return value
    return None


def _generator_hint(cfg):
    """返回预检阶段能推断出的 CMake 生成器信息（可能未知）。

    ``--check-config`` 在 clean 之前运行：clean 会删除的构建目录里那份
    ``CMakeCache.txt`` 不是本次运行的真实依据（真实执行 clean 后读不到），
    不能拿它推断生成器，否则可能因上一次的 NMake 缓存误报缺 nmake/cl。

    Args:
        cfg (dict): 完整配置。

    Returns:
        generator.Generator: 生成器信息。
    """
    build = cfg.get("build")
    return generator_info._resolve_generator(
        cfg.get("configure_args"), build, cfg.get("env"),
        use_cache=not _clean_invalidates_cache(cfg, build))


def _check_nmake_environment(cfg, env):
    """NMake 生成器需要 VS Developer 环境（vcvars）才能 configure。

    ``--check-config`` 此前只查 ``cmake``：干净 shell（未运行 vcvars64.bat）
    下预检 ok、configure 立刻因找不到 ``nmake``/``cl`` 失败（CI3-4）。NMake
    生成器（显式 ``-G "NMake Makefiles"``/``CMAKE_GENERATOR``，或
    ``[tools] make = "nmake"``）下预检 nmake 与 cl，缺失时给出可执行的
    vcvars 提示。

    Args:
        cfg (dict): 完整配置。
        env (dict | None): 合并后的环境。

    Raises:
        ConfigError: NMake 生成器下 nmake/cl 不在 PATH。
    """
    if not host.is_windows():
        return
    if cfg.get("build_system") != "cmake":
        return
    if (cfg.get("build_config") or {}).get("mode") != "auto":
        return
    generator = _generator_hint(cfg)
    make_name = (cfg.get("tools") or {}).get("make") or ""
    if not (generator.serial or tool_base_name(make_name) == "nmake"):
        return
    search_path = _search_path(env)
    missing = [name for name in ("nmake", "cl")
               if which(name, path=search_path) is None]
    if not missing:
        return
    raise ConfigError(
        "NMake Makefiles generator requires a Visual Studio developer "
        "environment; missing from PATH: {0}. Run vcvars64.bat (or open a "
        "Developer Command Prompt) before cxx-ci, or provide a complete MSVC "
        "environment via [env] (PATH/INCLUDE/LIB)".format(", ".join(missing)))


def print_header(cfg, prefix="[cxx-ci]"):
    """打印项目、根目录、并行度和构建目录。

    正常执行与 dry-run 的头部信息相同，只有前缀不同；两处各写一遍会让字段
    顺序和取值迟早不一致。

    Args:
        cfg (dict): 完整配置。
        prefix (str): 每行前缀，例如 ``[cxx-ci]`` 或 ``[dry-run]``。
    """
    print('{0} project: {1}'.format(prefix, cfg["name"]))
    print('{0} root: {1}'.format(prefix, cfg["root"]))
    print('{0} jobs: {1}'.format(prefix, cfg["jobs"]))
    print('{0} build: {1} ({2})'.format(
        prefix, cfg["build_system"],
        display_path(cfg["build"], cfg["root"])))
    if cfg["test_project"] is not None:
        print('{0} tests: {1} ({2})'.format(
            prefix, cfg["test_project"]["build_system"],
            display_path(cfg["test_project"]["build_dir"], cfg["root"])))


def _is_build_artifact(path, build_dirs):
    """判断路径是否位于构建目录内（构建产物预检时还不存在）。

    Args:
        path (str): 预检命令解析后的路径。
        build_dirs (tuple[str, ...]): 主工程与测试工程的构建目录。

    Returns:
        bool: 位于任一构建目录内时返回 True。
    """
    return any(build_dir and is_within(build_dir, path)
               for build_dir in build_dirs)


def _check_argv_command(command, cwd, label, build_dirs=()):
    """校验 argv 中带路径分隔符的命令在当前 cwd 下确实可执行。

    ``command_executable`` 对带路径的命令返回 None（可能是 build 产物），
    但 gate/hook/build 的用户命令不是产物，预检必须给出确定结论；否则
    ``--check-config`` 会显示 ok，而真实运行以 127/1 失败。

    ``[test].framework="custom"`` 的 argv 例外：位于构建目录内的命令是构建
    产物（与 gtest/qtest 的 ``executables`` 一致），预检不要求它此刻存在，
    否则干净树上连 build 阶段都进不去（CI2-6）。构建目录外的脚本仍严格校验。

    Args:
        command (str | list): 单条命令。
        cwd (str): 该命令执行时的工作目录。
        label (str): 报错前缀，例如 ``gate[1]``。
        build_dirs (tuple[str, ...]): 构建产物可能所在的构建目录；为空时
            所有带路径命令都必须存在。

    Raises:
        ConfigError: 构建目录外的带路径命令不存在或不可执行。
    """
    if isinstance(command, str) or not command:
        return
    executable = command[0]
    # 绝对路径判定必须用公共层语义：Python 3.13+ 的 ``os.path.isabs`` 在
    # Windows 上不再把 ``\foo``/``/foo`` 这类 rooted path（当前盘符根）当
    # 绝对路径，而执行层用的正是 :func:`is_absolute_path`。两边口径不一致时
    # 预检会把 rooted path 错误地 join 到 cwd 上（或在 POSIX 上把反斜杠当
    # 分隔符），与真实执行结果不符。
    absolute = is_absolute_path(executable)
    if not (absolute or os.sep in executable
            or (os.altsep and os.altsep in executable)):
        return
    path = executable if absolute else os.path.join(cwd, executable)
    if _is_build_artifact(path, build_dirs):
        return
    candidates = [path]
    if not absolute:
        # 与执行阶段的 resolve_command 同一口径：Windows 上含路径分隔符的
        # 相对命令写基名时补 .exe 再解析。预检若只认未补后缀的路径，会把
        # "执行时能跑"的配置在 --check-config 判成不可执行（退出码 2）。
        suffixed = executable_suffix_candidate(path)
        if suffixed is not None:
            candidates.append(suffixed)
    for candidate in candidates:
        if os.path.isfile(candidate) and host.is_executable(candidate):
            return
    raise ConfigError(
        "{0} command not executable: {1}".format(label, path))


def check_config(cfg, env=None):
    """执行配置预检，失败时抛出 ConfigError。

    路径和入口文件已由 :func:`cxx_tools.ci.config.load_config` 校验；这里
    询问全部阶段、跳过运行时也不会执行的阶段需要什么工具，另外校验输出
    目录、显式 test.cwd、gate/hook/自定义构建与测试命令的 argv，以及
    NMake 生成器所需的 MSVC 环境。

    工具必须按**实际执行时的环境**查找：``[env]`` 的 ``PATH`` 可能提供了
    只在该目录里的工具，也可能屏蔽了进程 PATH 里的工具。只用进程 PATH 会
    造成双向误判——合法配置被永久挡下，或被放行后运行期以 127 失败。

    Args:
        cfg (dict): 完整配置。
        env (dict | None): 合并 ``[env]`` 后的环境；None 表示沿用当前进程
            环境（直接调用本函数的场景）。

    Raises:
        ConfigError: 所需工具缺失，或输出目录、测试 cwd、命令、NMake 环境
            不合法。
    """
    log_dir = cfg["output"]["dir"]
    # 用 lexists：悬空的目录符号链接 exists() 为 False，但同样建不出日志目录
    # （makedirs 会因链接本身已存在而失败）。放行的话 --check-config 说 ok，
    # 真实运行却拿不到项目锁、以"cannot create ... File exists"退出 2。
    if os.path.lexists(log_dir) and not os.path.isdir(log_dir):
        raise ConfigError(
            "output.dir is not a directory: {0}".format(log_dir))
    gate = cfg.get("gate")
    if gate is not None:
        for index, command in enumerate(gate["commands"], 1):
            executable = command_executable(command)
            if executable:
                require_tool(executable, "gate[{0}] tool".format(index), env=env)
            else:
                _check_argv_command(
                    command, cfg["root"], "gate[{0}]".format(index))
    test = cfg.get("test")
    if (test is not None
            and skip_reason("test", cfg) is None
            and test.get("cwd_explicit") and not os.path.isdir(test["cwd"])):
        raise ConfigError(
            "test.cwd is not a directory: {0}".format(test["cwd"]))
    # 测试阶段还会合并 [test].env（可能再次覆盖 PATH），测试阶段用到的
    # 工具（ctest/custom 命令）必须在那一层环境里查找。
    test_env = None
    if test is not None and env is not None:
        test_env = host.merge_env(env, test["env"])
    hook = cfg.get("hooks")
    if hook is not None:
        executable = command_executable(hook["post"])
        if executable:
            require_tool(executable, "hook tool", env=env)
        else:
            _check_argv_command(hook["post"], cfg["root"], "hook")
    build_config = cfg.get("build_config") or {}
    if build_config.get("mode") == "command":
        _check_argv_command(build_config["command"], cfg["root"], "build")
    # test 已在上面取过一次并用于 test.cwd 检查，这里不要重复赋值：两处
    # 取值不同步时会让人以为检查的是不同的配置。
    if (test is not None
            and skip_reason("test", cfg) is None
            and test["framework"] == "custom"):
        # custom 命令可能是 build 阶段才产出的测试程序：位于构建目录内的
        # 路径不要求在预检时存在（CI2-6），构建目录外的脚本仍严格校验。
        build_dirs = [cfg["build"]]
        if cfg.get("test_project") is not None:
            build_dirs.append(cfg["test_project"]["build_dir"])
        for command in test["commands"]:
            _check_argv_command(command, test["cwd"], "test", build_dirs)
    for name in STAGE_NAMES:
        if skip_reason(name, cfg) is not None:
            continue
        stage_env = test_env if name == "test" else env
        for tool in tools_for_stage(name, cfg):
            require_tool(tool, "{0} tool".format(name), env=stage_env)
    # CMake 的 NMake 生成器把编译器/构建工具藏在 MSVC 环境里：只查 cmake 会
    # 让干净 shell 下 check-config 通过、configure 立刻失败（CI3-4）。
    _check_nmake_environment(cfg, env)


def print_plan(cfg):
    """打印执行计划，不产生任何副作用。

    Args:
        cfg (dict): 完整配置。
    """
    print_header(cfg, prefix="[dry-run]")

    gate = cfg.get("gate")
    if gate is not None:
        total = len(gate["commands"])
        for index, command in enumerate(gate["commands"], 1):
            print("[dry-run] gate {0}/{1}: {2}".format(
                index, total, display_command(command)))
        print("[dry-run] gate timeout: {0}s".format(gate["timeout_sec"]))

    for name in STAGE_NAMES:
        reason = skip_reason(name, cfg)
        if reason is not None:
            print("[dry-run] {0}: skipped ({1})".format(name, reason))
            continue
        run_stage(name, cfg, {}, cfg["jobs"], dry_run=True)

    hook = cfg.get("hooks")
    if hook is not None:
        # 与 gate 行一致：argv 必须按真实执行时的引用规则显示，否则含空格的
        # 参数在计划里无法区分是一个参数还是两个。
        print("[dry-run] hook post: {0}".format(display_command(hook["post"])))
        print("[dry-run] hook timeout: {0}s".format(hook["timeout_sec"]))

    test = cfg.get("test")
    if (test is not None
            and test["framework"] in DIRECT_TEST_FRAMEWORKS):
        print("[dry-run] test executable patterns: not verified until build")
    print("[dry-run] result: plan valid")
