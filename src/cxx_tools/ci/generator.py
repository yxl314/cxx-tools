# -*- coding: utf-8 -*-
"""CMake 生成器探测，以及多配置/串行生成器下的命令语义。

CMake 的生成器分两类，cxx-ci 的命令拼装必须区分：

- **单配置生成器**（Unix Makefiles/Ninja 等）在 configure 时确定构建类型
  （``CMAKE_BUILD_TYPE``），build/test 阶段不能传配置参数；
- **多配置生成器**（Visual Studio、Xcode、Ninja Multi-Config）在 build/test
  阶段用 ``--config``/``-C`` 选择配置，不传时只构建默认配置（Visual Studio
  为 Debug），``ctest`` 不传 ``-C`` 会报 ``Test not available without
  configuration``（CI3-1）；
- **NMake 生成器**不支持并行构建，``cmake --build --parallel`` 会被 CMake
  直接忽略（CI3-3）。

生成器信息有三个来源，按"用户意图优先、构建目录状态兜底"的顺序使用：

1. ``configure_args`` 里的 ``-G <生成器>``（``-G`` 与 ``-G<生成器>`` 两种写法）；
2. ``[env]`` 里的 ``CMAKE_GENERATOR``（CMake 同样读它）；
3. configure 之后写入的 ``<build_dir>/CMakeCache.txt``（``CMAKE_GENERATOR``/
   ``CMAKE_CONFIGURATION_TYPES``）。

前两个来源是显式意图，缓存只做兜底且不能覆盖它们。dry-run 发生在 clean
与 configure 之前：clean 会删除的构建目录里的旧缓存不是本次运行的真实依据
（真实执行 clean 后读不到它），此时只按前两个来源或"未知"推断；缓存不会被
clean 删除时仍可作为兜底。默认生成器要等 configure 之后才能确定——真实执行
时 configure 先跑完，build/test 一定读得到新缓存。
"""

import os
from collections import namedtuple

from .constants import DEFAULT_BUILD_CONFIG


#: 生成器名（大小写不敏感）含这些片段时视为多配置生成器。
MULTI_CONFIG_MARKERS = ("visual studio", "xcode", "multi-config")
#: 生成器名含这些片段时视为不支持并行构建的串行生成器。
SERIAL_GENERATOR_MARKERS = ("nmake",)

#: build_args 中属于"CMake 构建配置"而非原生构建工具的参数。
_CONFIG_ARG_NAMES = ("--config", "--build-config")


Generator = namedtuple("Generator", "name multi_config serial")


def is_multi_config(generator):
    """判断生成器名是否对应多配置生成器。

    Args:
        generator (str | None): 生成器名，例如 ``Visual Studio 18 2026``。

    Returns:
        bool: 多配置生成器返回 True。
    """
    if not generator:
        return False
    folded = generator.casefold()
    return any(marker in folded for marker in MULTI_CONFIG_MARKERS)


def is_serial(generator):
    """判断生成器名是否对应不支持并行构建的生成器（NMake）。

    Args:
        generator (str | None): 生成器名。

    Returns:
        bool: NMake 生成器返回 True。
    """
    if not generator:
        return False
    folded = generator.casefold()
    return any(marker in folded for marker in SERIAL_GENERATOR_MARKERS)


def generator_from_configure_args(configure_args):
    """从 configure 参数里提取显式指定（``-G``）的生成器名。

    Args:
        configure_args (list[str] | tuple[str, ...]): configure 参数。

    Returns:
        str | None: 生成器名；未显式指定时返回 None。
    """
    args = list(configure_args or ())
    for index, arg in enumerate(args):
        if arg == "-G" and index + 1 < len(args):
            return args[index + 1]
        if arg.startswith("-G "):
            # 少数用户会把整个 "-G Generator" 写成一个 TOML 字符串元素。
            value = arg[3:].strip()
            if value:
                return value
        if arg.startswith("-G") and len(arg) > 2:
            # cmake 支持 -G<生成器>（值与开关相连）与 -G <生成器> 两种写法。
            return arg[2:]
    return None


def generator_from_env(env):
    """从环境变量表里提取 ``CMAKE_GENERATOR``。

    Windows 的环境变量名大小写不敏感，这里按 casefold 比较，与执行阶段
    合并环境的语义一致。

    Args:
        env (dict | None): 环境变量表。

    Returns:
        str | None: CMAKE_GENERATOR 的值；未设置时返回 None。
    """
    if not env:
        return None
    for name, value in env.items():
        if str(name).casefold() == "cmake_generator" and value:
            return str(value)
    return None


def read_cmake_cache(build_dir):
    """读取 ``CMakeCache.txt``，返回 ``变量名 -> 值`` 的映射。

    只读、失败即视为没有缓存（没有缓存不是错误：dry-run 与首次运行都可能
    还没 configure）。缓存行格式为 ``NAME:TYPE=VALUE``。

    Args:
        build_dir (str | None): 构建目录。

    Returns:
        dict[str, str]: 缓存变量；文件不存在/读不出来时为空表。
    """
    if not build_dir:
        return {}
    path = os.path.join(build_dir, "CMakeCache.txt")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            lines = stream.read().splitlines()
    except OSError:
        return {}
    values = {}
    for line in lines:
        if not line or line.startswith(("#", "//")):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            continue
        values[key.split(":", 1)[0]] = value
    return values


def resolve_generator(configure_args, build_dir=None, env=None):
    """综合配置参数、环境与缓存，返回生成器信息（公开入口）。

    构建目录现有缓存只作为兜底来源；dry-run/预检在 clean 之前运行、需要忽略
    即将被 clean 删除的旧缓存时，内部调用 :func:`_resolve_generator` 并传
    ``use_cache=False``。

    Args:
        configure_args (list[str] | tuple[str, ...]): configure 参数。
        build_dir (str | None): 构建目录。
        env (dict | None): 合并后的环境变量。

    Returns:
        Generator: 生成器信息。
    """
    return _resolve_generator(configure_args, build_dir, env, use_cache=True)


def _resolve_generator(configure_args, build_dir=None, env=None,
                       use_cache=True):
    """综合配置参数、环境与缓存，返回生成器信息（内部实现）。

    优先级：显式 ``-G`` > ``[env].CMAKE_GENERATOR`` > 构建目录缓存。显式
    生成器是用户意图，缓存只是"上次运行留下了什么"的兜底：缓存里的
    ``CMAKE_CONFIGURATION_TYPES`` 不能反过来把显式单配置生成器（如
    ``-G Ninja``）判成多配置——那会让同一份配置在 dry-run 与真实执行里
    得到不同的 build/test 命令。

    Args:
        configure_args (list[str] | tuple[str, ...]): 该构建单元的 configure
            参数（显式 ``-G`` 优先）。
        build_dir (str | None): 构建目录；存在 ``CMakeCache.txt`` 时作为
            生成器的兜底来源。
        env (dict | None): 合并后的环境变量；读取 ``CMAKE_GENERATOR``。
        use_cache (bool): 是否允许读取 ``build_dir/CMakeCache.txt``。
            ``--dry-run``/``--check-config`` 在 clean 之前运行：clean 会删除
            的构建目录里那份缓存不是本次运行的真实依据（真实执行 clean 后
            读不到它），调用方应传 False，让计划按"未知/显式 -G"推断。

    Returns:
        Generator: ``name`` 可能为 None（未知）；``multi_config`` 只在生成器
        来自缓存时参考缓存的 ``CMAKE_CONFIGURATION_TYPES``（某些生成器没有
        可识别的名字，但有配置类型列表）。
    """
    explicit = (generator_from_configure_args(configure_args)
                or generator_from_env(env))
    cache = read_cmake_cache(build_dir) if use_cache else {}
    if explicit is not None:
        # 显式生成器优先：旧缓存（可能是上一次用别的生成器留下的）不得
        # 覆盖它，尤其不能用 CMAKE_CONFIGURATION_TYPES 把它判成多配置。
        name = explicit
        multi_config = is_multi_config(name)
    else:
        name = cache.get("CMAKE_GENERATOR") or None
        multi_config = (is_multi_config(name)
                        or bool(cache.get("CMAKE_CONFIGURATION_TYPES")))
    return Generator(name=name, multi_config=multi_config,
                     serial=is_serial(name))


def split_config_args(args):
    """从 build_args 中分离 CMake 构建配置参数。

    ``build_args`` 按文档是"传给原生构建工具的参数"，但用户按 CMake 习惯写
    ``--config Release`` 时，``cmake --build`` 会把它放到 ``--`` 之后交给
    MSBuild，触发 ``MSB1001: 未知开关``（CI3-2）。这里把它识别出来、提到
    ``--`` 之前交给 cmake 自己解释。

    Args:
        args (list[str] | tuple[str, ...]): build_args 或 build 命令参数。

    Returns:
        tuple[str | None, list[str]]: ``(配置名, 剩余的原生参数)``。
    """
    rest = []
    config = None
    args = list(args or ())
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in _CONFIG_ARG_NAMES and index + 1 < len(args):
            config = args[index + 1]
            index += 2
            continue
        matched = False
        for name in _CONFIG_ARG_NAMES:
            if arg.startswith(name + "="):
                config = arg.split("=", 1)[1]
                matched = True
                break
        if not matched:
            rest.append(arg)
        index += 1
    return config, rest


def configured_build_config(cfg, build_args=None):
    """返回流水线使用的构建配置名。

    Args:
        cfg (dict): 完整配置。
        build_args (list[str] | None): 该构建单元的 build_args；None 表示
            使用主工程的 ``cfg["build_args"]``。

    Returns:
        str: 构建配置名；未显式配置时为 ``Debug``。
    """
    build_config = cfg.get("build_config") or {}
    config = build_config.get("config") or DEFAULT_BUILD_CONFIG
    if build_config.get("config_explicit"):
        return config
    if build_args is None:
        build_args = cfg.get("build_args") or ()
    arg_config = split_config_args(build_args)[0]
    return arg_config or config


def explicit_build_config(cfg, build_args=None):
    """返回用户**显式**指定的构建配置名；未显式指定时返回 None。

    单配置生成器下只有用户显式指定配置时才往 configure 追加
    ``-DCMAKE_BUILD_TYPE``：默认值 ``Debug`` 不能悄悄改变既有行为
    （此前不写任何配置参数），否则所有 Linux 项目都会从"未设置构建类型"
    变成 Debug。

    Args:
        cfg (dict): 完整配置。
        build_args (list[str] | None): 该构建单元的 build_args。

    Returns:
        str | None: 显式配置名；没有时返回 None。
    """
    build_config = cfg.get("build_config") or {}
    if build_config.get("config_explicit"):
        return build_config.get("config") or DEFAULT_BUILD_CONFIG
    if build_args is None:
        build_args = cfg.get("build_args") or ()
    return split_config_args(build_args)[0]


def has_cmake_build_type(configure_args):
    """判断 configure 参数里是否已经写了 ``CMAKE_BUILD_TYPE``。

    Args:
        configure_args (list[str] | tuple[str, ...]): configure 参数。

    Returns:
        bool: 已显式指定构建类型时返回 True。
    """
    args = list(configure_args or ())
    for index, arg in enumerate(args):
        if arg == "-D" and index + 1 < len(args):
            if args[index + 1].startswith("CMAKE_BUILD_TYPE="):
                return True
        if arg.startswith("-DCMAKE_BUILD_TYPE="):
            return True
    return False


def has_ctest_config(args):
    """判断 ctest 参数里是否已经指定了配置（避免重复追加 ``-C``）。

    Args:
        args (list[str] | tuple[str, ...]): ``[test].args``。

    Returns:
        bool: 已指定配置时返回 True。
    """
    args = list(args or ())
    for index, arg in enumerate(args):
        if arg in ("-C", "--build-config"):
            if index + 1 < len(args):
                return True
            continue
        if arg.startswith("--build-config="):
            return True
        if arg.startswith("-C") and len(arg) > 2:
            return True
    return False


def unit_generator(unit, env=None):
    """返回某个构建单元的生成器信息（公开入口）。

    Args:
        unit (BuildUnit | object): 带 ``configure_args`` 与 ``build_dir`` 的
            构建单元。
        env (dict | None): 合并后的环境变量。

    Returns:
        Generator: 生成器信息。
    """
    return _resolve_generator(unit.configure_args, unit.build_dir, env,
                              use_cache=True)


def _unit_generator(unit, env=None, use_cache=True):
    """返回某个构建单元的生成器信息（内部实现，可关闭缓存读取）。

    Args:
        unit (BuildUnit | object): 带 ``configure_args`` 与 ``build_dir`` 的
            构建单元。
        env (dict | None): 合并后的环境变量。
        use_cache (bool): 是否允许读取该单元的 ``CMakeCache.txt``；dry-run/
            预检在 clean 之前运行时应传 False。

    Returns:
        Generator: 生成器信息。
    """
    return _resolve_generator(unit.configure_args, unit.build_dir, env,
                              use_cache=use_cache)
