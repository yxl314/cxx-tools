# -*- coding: utf-8 -*-
"""流水线阶段：四个 plan 函数与一个统一执行器。

每个阶段"要跑什么"由 plan 函数回答（公开 ``plan_*``；dry-run 走内部
``_plan_*``，以便忽略将被 clean 删除的旧缓存）；plan 函数只读文件系统、
不产生副作用，能静态展开的阶段 dry-run 与真实执行读同一份结果（test 的
产物匹配需在执行期展开，dry-run 只显示模式串）；"怎么跑"（准备目录/
环境、逐条执行、失败策略、日志前缀）集中在 :func:`run_stage`，不用阶段类
与钩子方法区分。阶段差异只用简单分支表达：clean 的删除、configure 的逐
单元建目录、build 的运行期目录检查、test 的环境准备与执行期可执行文件
展开。
"""

import os

from ..common import host
from ..common.fs import remove_tree

from .command import display_command, is_link, run_command
from cxx_tools.common.pathmatch import expand_glob, has_glob
from cxx_tools.common.paths import (display_path, is_within,
                                    path_key)
from ..common.errors import ConfigError
from . import generator as generator_info
from .env import get_env, set_env
from .errors import StageError
from .lock import lock_path_for
from .paths import expand_clean_targets
from .steps import (Step, as_command, build_units, command_executable,
                    expand_executables, unit_tool_names)
from ..common.test_config import DIRECT_TEST_FRAMEWORKS
from ..common.buildtools import jobs_args


#: 阶段执行顺序，也是执行循环与 dry-run 的展示顺序。
STAGE_NAMES = ("clean", "configure", "build", "test")

#: 一条命令失败后中止本阶段的阶段。test 例外：CI 想一次看到全部失败用例。
_STOP_ON_FIRST_FAILURE = frozenset(("clean", "configure", "build"))


def plan_clean():
    """返回 clean 阶段的步骤。

    本阶段用 ``common.fs.remove_tree`` 删除目标路径（Windows 只读属性清理 +
    有限重试），不执行命令，因此步骤恒为空；要删除的路径由配置的
    ``clean_targets`` 决定，见 :func:`describe_stage`。

    Returns:
        list: 恒为空列表。
    """
    return []


def plan_configure(cfg):
    """返回每个构建单元的 configure 命令（公开入口，按真实执行时缓存有效）。

    dry-run 在 clean 之前规划，需要忽略即将被 clean 删除的旧缓存，走内部
    :func:`_plan_configure` 并传 ``pre_clean=True``。

    Args:
        cfg (dict): 完整配置。

    Returns:
        list: :class:`Step` 列表。
    """
    return _plan_configure(cfg, pre_clean=False)


def _plan_configure(cfg, pre_clean=False):
    """返回每个构建单元的 configure 命令（内部实现，可忽略将被删的旧缓存）。

    configure 不使用并行度：并行参数只属于 build/test 阶段。多配置生成器
    （Visual Studio/Xcode/Ninja Multi-Config）在 configure 阶段不选配置，配置
    名只通过 build 的 ``--config`` 与 ctest 的 ``-C`` 生效；已知是多配置时
    不再追加 ``-DCMAKE_BUILD_TYPE``（CMake 会报 "Manually-specified variables
    were not used by the project"，且按 ``CMAKE_BUILD_TYPE`` 分支的工程会被
    误导）。单配置生成器（Ninja/Makefiles）与"生成器未知"时仍按显式
    ``[build].config`` 追加 ``-DCMAKE_BUILD_TYPE``（CI3-2）；用户自己写了
    ``CMAKE_BUILD_TYPE`` 时不覆盖。

    Args:
        cfg (dict): 完整配置。
        pre_clean (bool): dry-run 在 clean 之前运行。为 True 时忽略即将
            被 clean 删除的构建目录里的旧缓存（见
            :func:`_clean_invalidates_cache`），使计划与真实执行同源。

    Returns:
        list: :class:`Step` 列表。
    """
    steps = []
    for unit in build_units(cfg):
        if unit.build_system == "cmake":
            source = os.path.dirname(unit.project_file)
            base = [cfg["tools"]["cmake"], source]
        else:
            base = [cfg["tools"]["qmake"], unit.project_file]
        args = list(unit.configure_args)
        if unit.build_system == "cmake":
            explicit = generator_info.explicit_build_config(
                cfg, unit.build_args)
            if explicit and not generator_info.has_cmake_build_type(args):
                # 生成器在 configure 前只能从 -G/CMAKE_GENERATOR/既有缓存
                # 判定：已知是多配置时不要往 configure 塞 CMAKE_BUILD_TYPE
                # （配置名由 build 的 --config、ctest 的 -C 负责）；未知时
                # 保持原行为，无法可靠预判默认生成器。
                generator = _unit_generator(cfg, unit, pre_clean)
                if not generator.multi_config:
                    args.append(
                        "-DCMAKE_BUILD_TYPE={0}".format(explicit))
        steps.append(Step(
            label="{0}:configure".format(unit.label),
            command=tuple(base + args),
            cwd=unit.build_dir,
            log_name=("configure" if unit.label == "main"
                      else "configure-test"),
            mode=cfg["output"]["build"]))
    return steps


def _custom_build(cfg):
    """返回自定义构建的 ``(命令, 工作目录)``；自动模式返回 None。

    Args:
        cfg (dict): 完整配置。

    Returns:
        tuple | None: ``(命令, cwd)`` 或 None。
    """
    build_config = cfg["build_config"]
    if build_config["mode"] == "auto":
        return None
    if build_config["mode"] == "script":
        return as_command([build_config["script"]]), cfg["root"]
    return as_command(build_config["command"]), cfg["root"]


def _cmake_build_command(cfg, unit, jobs, pre_clean=False):
    """拼装 ``cmake --build`` 命令（感知多配置/串行生成器）。

    - 多配置生成器必须显式 ``--config``：不传时 Visual Studio 只构建 Debug，
      配置选择入口 ``[build].config`` 由此生效（CI3-2）；
    - ``build_args`` 里的 ``--config``/``--build-config`` 提到 ``--`` 之前，
      否则会被透传给 MSBuild 触发 ``MSB1001``（CI3-2）；
    - NMake 生成器不支持并行构建，不追加 ``--parallel``（CI3-3）。

    Args:
        cfg (dict): 完整配置。
        unit (BuildUnit): 参与构建的单元。
        jobs (int): 并行度。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 时忽略即将
            被 clean 删除的旧缓存。

    Returns:
        list: 命令 argv。
    """
    generator = _unit_generator(cfg, unit, pre_clean)
    arg_config, native = generator_info.split_config_args(unit.build_args)
    command = [cfg["tools"]["cmake"], "--build", "."]
    if arg_config is not None:
        command.extend(["--config", arg_config])
    elif generator.multi_config:
        command.extend(["--config", generator_info.configured_build_config(
            cfg, unit.build_args)])
    if jobs and jobs > 0 and not generator.serial:
        command.extend(["--parallel", str(jobs)])
    if native:
        # 用户参数按原生构建工具参数处理；已有 "--" 开头时原样接上。
        command.extend(native if native[0] == "--" else ["--"] + native)
    return command


def plan_build(cfg, jobs):
    """返回编译命令；自定义模式下就是那条脚本或命令（公开入口）。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。

    Returns:
        list: :class:`Step` 列表。
    """
    return _plan_build(cfg, jobs, pre_clean=False)


def _plan_build(cfg, jobs, pre_clean=False):
    """返回编译命令（内部实现，可忽略将被删的旧缓存）。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 时忽略即将
            被 clean 删除的旧缓存。

    Returns:
        list: :class:`Step` 列表。
    """
    custom = _custom_build(cfg)
    if custom is not None:
        command, cwd = custom
        return [Step(label="build", command=command, cwd=cwd,
                     log_name="build", mode=cfg["output"]["build"])]
    steps = []
    for unit in build_units(cfg):
        if unit.build_system == "cmake":
            base = _cmake_build_command(cfg, unit, jobs, pre_clean)
        else:
            # 纯 make 工程没有中间层，-jN 直接给 make；nmake 不认这个参数。
            base = [cfg["tools"]["make"]] + jobs_args(
                list(unit.build_args), jobs, cfg["tools"]["make"])
        steps.append(Step(
            label="{0}:build".format(unit.label),
            command=tuple(base),
            cwd=unit.build_dir,
            log_name="build" if unit.label == "main" else "build-test",
            mode=cfg["output"]["build"]))
    return steps


def _ctest_unit(cfg):
    """返回决定 ctest 生成器信息的构建单元参数。

    ctest 在 ``[test].cwd`` 里找 ``CTestTestfile.cmake``；存在独立测试工程
    时该目录是测试工程的构建目录，生成器/配置名要按测试工程自己的
    configure/build 参数判断，不能借主工程的。

    Args:
        cfg (dict): 完整配置。

    Returns:
        tuple[list[str], str | None]: ``(configure_args, build_args)``；没有
        测试工程或 cwd 指向主构建目录时用主工程参数。
    """
    test_project = cfg.get("test_project")
    test = cfg.get("test") or {}
    if test_project is not None and test.get("cwd"):
        if path_key(test_project["build_dir"]) == path_key(test["cwd"]):
            return (list(test_project.get("configure_args") or []),
                    test_project.get("build_args"))
    return list(cfg.get("configure_args") or []), cfg.get("build_args")


def _ctest_steps(cfg, jobs, pre_clean=False):
    """构造 ctest 步骤；多配置生成器自动补 ``-C <config>``。

    多配置生成器（Visual Studio/Xcode/Ninja Multi-Config）下 ctest 不带
    ``-C`` 会报 ``Test not available without configuration``、所有用例
    "Not Run"（CI3-1）。生成器在 configure 之后从 ``CMakeCache.txt`` 判定；
    dry-run 时若有显式 ``-G``/``CMAKE_GENERATOR`` 也能判定；clean 会删除的
    旧缓存不能作为依据（见 :func:`_clean_invalidates_cache`）。用户自己在
    ``[test].args`` 里写了 ``-C``/``--build-config`` 时不重复追加。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 时忽略即将
            被 clean 删除的旧缓存。

    Returns:
        list: :class:`Step` 列表。
    """
    test = cfg["test"]
    command = [cfg["tools"]["ctest"], "--output-on-failure"]
    if jobs and jobs > 0:
        command.extend(["--parallel", str(jobs)])
    configure_args, build_args = _ctest_unit(cfg)
    generator = _ctest_generator(cfg, configure_args, pre_clean)
    if generator.multi_config and not generator_info.has_ctest_config(
            test["args"]):
        command.extend(["-C", generator_info.configured_build_config(
            cfg, build_args)])
    command.extend(test["args"])
    return [Step(label="test", command=tuple(command), cwd=test["cwd"],
                 log_name="test-ctest", mode=cfg["output"]["test"])]


def _test_steps(cfg, jobs, required, pre_clean=False):
    """构造测试步骤。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        required (bool): 为 True 时测试可执行文件必须已存在。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 时忽略即将
            被 clean 删除的旧缓存。

    Returns:
        list: :class:`Step` 列表。
    """
    test = cfg["test"]
    mode = cfg["output"]["test"]
    if test["framework"] == "ctest":
        return _ctest_steps(cfg, jobs, pre_clean)
    if test["framework"] in DIRECT_TEST_FRAMEWORKS:
        names = expand_executables(test["executables"], cfg["root"], required)
        return [Step(label="test-{0}".format(index),
                     command=tuple([name] + list(test["args"])),
                     cwd=test["cwd"], log_name="test-{0}".format(index),
                     mode=mode)
                for index, name in enumerate(names, 1)]
    return [Step(label="test-{0}".format(index),
                 command=as_command(command),
                 cwd=test["cwd"], log_name="test-{0}".format(index), mode=mode)
            for index, command in enumerate(test["commands"], 1)]


def plan_test(cfg, jobs):
    """返回测试命令（公开入口）。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。

    Returns:
        list: :class:`Step` 列表。
    """
    return _plan_test(cfg, jobs, pre_clean=False)


def _plan_test(cfg, jobs, pre_clean=False):
    """返回测试命令（内部实现，可忽略将被删的旧缓存）。

    gtest/qtest 的可执行文件由 build 阶段产出，dry-run 时可能还不存在：此时
    按模式串显示，执行时再严格展开（同一个 :func:`_test_steps`，两种模式）。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 时忽略即将
            被 clean 删除的旧缓存。

    Returns:
        list: :class:`Step` 列表。
    """
    return _test_steps(cfg, jobs, required=False, pre_clean=pre_clean)


def _plan(name, cfg, jobs, required=False, pre_clean=False):
    """按阶段名取计划；执行 test 时传 ``required=True`` 严格展开产物。

    Args:
        name (str): 阶段名。
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        required (bool): 仅 test 使用：为 True 时可执行文件必须已存在。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 时忽略即将
            被 clean 删除的旧缓存。

    Returns:
        list: :class:`Step` 列表。

    Raises:
        ValueError: 阶段名未知。
    """
    if name == "clean":
        return plan_clean()
    if name == "configure":
        return _plan_configure(cfg, pre_clean)
    if name == "build":
        return _plan_build(cfg, jobs, pre_clean)
    if name == "test":
        if required:
            return _test_steps(cfg, jobs, required=True,
                               pre_clean=pre_clean)
        return _plan_test(cfg, jobs, pre_clean)
    raise ValueError("unknown stage: {0}".format(name))


def skip_reason(name, cfg):
    """返回阶段跳过原因；None 表示照常执行。

    Args:
        name (str): 阶段名。
        cfg (dict): 完整配置。

    Returns:
        str | None: 跳过原因；None 表示照常执行。
    """
    if name == "configure" and cfg["build_config"]["mode"] != "auto":
        return "custom build"
    if name == "test":
        test = cfg["test"]
        if test is None or test["framework"] == "none":
            return "no tests configured"
    return None


def tools_for_stage(name, cfg):
    """返回阶段需要的外部工具。

    只列**外部工具**，不列本阶段自己构建出来的产物——测试可执行文件是
    build 阶段的产物，预检时不该要求它们已经存在。

    Args:
        name (str): 阶段名。
        cfg (dict): 完整配置。

    Returns:
        list: 工具名列表，可以含绝对路径。

    Raises:
        ValueError: 阶段名未知。
    """
    if name == "clean":
        return []
    if name == "configure":
        return unit_tool_names(cfg, "cmake", "qmake")
    if name == "build":
        custom = _custom_build(cfg)
        if custom is not None:
            executable = command_executable(custom[0])
            return [executable] if executable else []
        return unit_tool_names(cfg, "cmake", "make")
    if name == "test":
        test = cfg["test"]
        if test["framework"] == "ctest":
            return [cfg["tools"]["ctest"]]
        if test["framework"] in DIRECT_TEST_FRAMEWORKS:
            return []
        executables = []
        for command in test["commands"]:
            executable = command_executable(command)
            if executable:
                executables.append(executable)
        return executables
    raise ValueError("unknown stage: {0}".format(name))


def prepare_stage(name, cfg, env, jobs):
    """执行前的准备：检查运行期前提、产出本阶段环境变量。

    需要建目录的阶段（configure）不在这里一次性建目录，而是执行到该单元时
    才建它自己的目录（见 :func:`_execute_configure`），避免主工程 configure
    失败时测试工程的空目录已经存在、让后续阶段误以为 configure
    成功过。

    Args:
        name (str): 阶段名。
        cfg (dict): 完整配置。
        env (dict): 进入本阶段时的环境变量。
        jobs (int): 并行度。

    Returns:
        dict: 供本阶段命令使用的环境变量。

    Raises:
        StageError: 运行期前提不满足（构建目录/测试工作目录不存在等）。
    """
    if name == "build":
        if _custom_build(cfg) is not None:
            return env
        for unit in build_units(cfg):
            if not os.path.isdir(unit.build_dir):
                raise StageError(
                    "build directory does not exist; run configure first: {0}"
                    .format(unit.build_dir))
        return env
    if name == "test":
        test = cfg["test"]
        cwd = test["cwd"]
        if not os.path.isdir(cwd):
            raise StageError("test cwd does not exist: {0}".format(cwd))
        result = host.merge_env(env, test["env"])
        # 注入变量同样按大小写不敏感写入：Windows 上用户可能在 [test].env 里
        # 写 qt_qpa_platform/jobs 变体，裸 dict 赋值会留下重复键。
        if (test["framework"] == "qtest"
                and get_env(result, "QT_QPA_PLATFORM") is None):
            set_env(result, "QT_QPA_PLATFORM", "offscreen")
        set_env(result, "JOBS", str(jobs))
        return result
    return env


def _clean_scope(cfg):
    """返回 clean 的安全作用域：受保护的源码目录与允许清理的构建目录。

    ``clean_targets`` 只保存模式串，执行期重新展开时需要与加载期相同的
    校验上下文；主工程源码目录与测试工程源码目录都必须受保护。

    Args:
        cfg (dict): 完整配置。

    Returns:
        tuple[list[str], list[str]]: ``(源码目录列表, 构建目录列表)``。
    """
    sources = []
    allowed = []
    source = cfg.get("source")
    if source:
        sources.append(source)
    build = cfg.get("build")
    if build:
        allowed.append(build)
    test_project = cfg.get("test_project")
    if test_project is not None:
        sources.append(test_project["source_dir"])
        allowed.append(test_project["build_dir"])
    return sources, allowed


def _clean_invalidates_cache(cfg, build_dir):
    """判断 clean 阶段是否会删除构建目录，使其中的 ``CMakeCache.txt`` 失效。

    ``--dry-run`` / ``--check-config`` 在 clean **之前**运行，而真实流水线
    先 clean（默认会删除构建目录）再 configure：此时把旧缓存当生成器依据，
    计划里的 configure/build/test 命令就会与真实执行不一致。clean 不会删到
    该目录时缓存仍然有效，照常作为兜底来源。

    这里只做只读的词法展开（与 :func:`_execute_clean` 同一"字面路径优先、
    否则按 glob 展开"规则），不复用 :func:`expand_clean_targets` 的边界校验：
    计划阶段不需要、也不应该为了判断缓存是否失效去解析真实路径或做边界探测。

    Args:
        cfg (dict): 完整配置。
        build_dir (str | None): 构建目录；为空时返回 False。

    Returns:
        bool: clean 会删除该目录（或它的祖先）时返回 True。
    """
    if not build_dir:
        return False
    targets = cfg.get("clean_targets") or ()
    if not targets:
        return False
    build_key = path_key(build_dir)
    for pattern in targets:
        if os.path.lexists(pattern):
            # 与执行期一致：已存在的字面路径即使含 ``*?[`` 也不当 glob。
            candidates = [pattern]
        elif has_glob(pattern):
            candidates = expand_glob(pattern)
        else:
            candidates = []
        for path in candidates:
            target_key = path_key(path)
            if (build_key == target_key
                    or build_key.startswith(target_key + os.sep)):
                return True
    return False


def _unit_generator(cfg, unit, pre_clean):
    """返回构建单元的生成器信息。

    Args:
        cfg (dict): 完整配置。
        unit (BuildUnit): 构建单元。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 且 clean 会
            删除该单元的构建目录时，忽略目录里的旧缓存。

    Returns:
        generator.Generator: 生成器信息。
    """
    if pre_clean and _clean_invalidates_cache(cfg, unit.build_dir):
        return generator_info.resolve_generator(
            unit.configure_args, env=cfg.get("env"))
    return generator_info.unit_generator(unit, cfg.get("env"))


def _ctest_generator(cfg, configure_args, pre_clean):
    """返回 ctest 的生成器信息（按 ``[test].cwd`` 读缓存）。

    Args:
        cfg (dict): 完整配置。
        configure_args (list[str]): 决定该目录生成器的 configure 参数。
        pre_clean (bool): dry-run 在 clean 之前运行；为 True 且 clean 会
            删除测试 cwd 时，忽略目录里的旧缓存。

    Returns:
        generator.Generator: 生成器信息。
    """
    cwd = (cfg.get("test") or {}).get("cwd")
    if pre_clean and _clean_invalidates_cache(cfg, cwd):
        return generator_info.resolve_generator(
            configure_args, env=cfg.get("env"))
    return generator_info.resolve_generator(
        configure_args, cwd, cfg.get("env"))


def describe_stage(name, cfg, jobs):
    """返回 dry-run 要打印的行。

    只读：不建目录、不改环境、不执行命令。clean 的 dry-run 显示配置里的
    模式串；glob 额外显示当前匹配数（不冻结，真正删除时还会重新展开）。

    Args:
        name (str): 阶段名。
        cfg (dict): 完整配置。
        jobs (int): 并行度。

    Returns:
        list[str]: 每行一个字符串。

    Raises:
        ValueError: 阶段名未知。
    """
    if name == "clean":
        targets = list(cfg["clean_targets"])
        if not targets:
            return ["clean: nothing"]
        parts = []
        for pattern in targets:
            display = display_path(pattern, cfg["root"])
            # 与执行期 expand_clean_targets 同一口径：字面路径已存在时按字面
            # 处理，即使名字里带 ``*?[`` 也不当 glob（``build[1]`` 是合法目录
            # 名）。dry-run 若仍按 glob 展开，会显示"0/1 matches"并把用户引向
            # 另一个（或根本不存在的）目标。
            if has_glob(pattern) and not os.path.lexists(pattern):
                count = len(expand_glob(pattern))
                parts.append("{0} ({1} {2})".format(
                    display, count, "match" if count == 1 else "matches"))
            else:
                keep = _log_dir_to_preserve(cfg, pattern)
                if keep is not None:
                    display += " (kept log dir {0})".format(
                        display_path(keep, cfg["root"]))
                parts.append(display)
        return ["clean: {0}".format(", ".join(parts))]
    lines = []
    # dry-run 在所有阶段之前运行：configure/build/test 的计划必须按 clean
    # 之后的实际状态推断（clean 会删除的旧缓存不是本次运行的依据）。
    for step in _plan(name, cfg, jobs, pre_clean=True):
        note = ""
        if step.cwd != cfg["root"]:
            note = " (cwd={0})".format(display_path(step.cwd, cfg["root"]))
        lines.append("{0}: {1}{2}".format(
            step.label, display_command(step.command), note))
    return lines


def _run_steps(name, cfg, env, steps, fail_on_no_tests=False):
    """逐个执行步骤并按需汇总失败。

    Args:
        name (str): 阶段名，用于日志前缀与失败策略。
        cfg (dict): 完整配置。
        env (dict): 已准备好的环境变量。
        steps (list): :class:`Step` 列表。
        fail_on_no_tests (bool): ctest 零测试时按失败处理。

    Returns:
        bool: 全部成功返回 True。
    """
    if not steps:
        return True
    failed = []
    for step in steps:
        ok = run_command(
            step.command, step.cwd, env, name, cfg["root"],
            mode=step.mode, log_dir=cfg["output"]["dir"],
            log_name=step.log_name,
            fail_on_no_tests=fail_on_no_tests)
        if ok:
            continue
        failed.append(step)
        if name in _STOP_ON_FIRST_FAILURE:
            return False
    if failed:
        print("[{0}] {1} command(s) failed:".format(name, len(failed)))
        for step in failed:
            print("[{0}]   {1}: {2}".format(
                name, step.label, display_command(step.command)))
    return not failed


def _remove_entry(path):
    """删除单个文件、符号链接、junction 或目录。

    链接只删除目录项本身，绝不跟随：``common.fs.remove_tree`` 不把 Windows
    junction 当普通目录递归（会删掉链接目标里的真实文件），junction 也不能
    按文件删除（``DeleteFile`` 失败），因此这里先按 :func:`is_link` 判定，
    文件链接走 unlink、目录链接/重解析点退回 ``rmdir`` 删除目录项本身。

    其余路径复用一个跨平台删除助手 ``remove_tree``：它在 Windows 上先清
    "只读"属性再有限重试，避免构建目录里的只读产物让 clean 阶段直接失败
    （与 pkg/standardize 的删除口径一致）。

    Args:
        path (str): 要删除的路径。
    """
    if is_link(path):
        try:
            os.remove(path)
        except OSError:
            # Windows junction / 目录重解析点：只能 rmdir 删除目录项本身。
            os.rmdir(path)
        return
    remove_tree(path)


def _remove_tree_keeping(path, keep):
    """删除目录 ``path``，但保留其中的 ``keep``（目录子树或单个文件）。

    只保留 ``keep`` 本身与通向它的父目录；``keep`` 可能是要保留的日志目录
    子树，也可能是日志目录里的项目锁文件。其余条目（包括构建产物）全部删除。

    Args:
        path (str): 要删除的目录。
        keep (str): 要保留的目录或文件，必须位于 ``path`` 内。

    Raises:
        OSError: 删除失败时由调用方收敛成 clean 阶段失败。
    """
    for entry in os.listdir(path):
        child = os.path.join(path, entry)
        if path_key(child) == path_key(keep):
            continue
        if is_link(child):
            # 链接只删目录项，不递归：递归会跟到链接目标，把不属于清理目标
            # 的内容一并删掉。
            _remove_entry(child)
            continue
        if is_within(child, keep):
            _remove_tree_keeping(child, keep)
        else:
            _remove_entry(child)


def _log_dir_to_preserve(cfg, path, warn=False):
    """返回 clean 目标内需要保留的日志目录。

    ``[output].dir`` 位于构建目录内时，gate 在 clean **之前**就把本次运行的
    日志写进去了；clean 把整个构建目录删掉会让刚写的 gate 日志消失且没有
    任何提示（CI2-5）。日志目录严格位于目标内时保留它；正好等于目标时无法
    既清理又保留，按原语义删除并告警。

    Args:
        cfg (dict): 完整配置。
        path (str): clean 候选路径。
        warn (bool): 相等无法保留时是否打印告警。

    Returns:
        str | None: 位于 ``path`` 内且需要保留的日志目录；不需要时返回 None。
    """
    log_dir = (cfg.get("output") or {}).get("dir")
    if not log_dir or is_link(path) or not os.path.isdir(path):
        return None
    if not os.path.isdir(log_dir):
        return None
    if path_key(path) == path_key(log_dir):
        if warn:
            print("[clean] warning: output.dir equals the clean target {0}; "
                  "logs written before clean are removed".format(
                      display_path(path, cfg["root"])))
        return None
    if not is_within(path, log_dir):
        return None
    if not _reached_through_links(path, log_dir):
        return log_dir
    if warn:
        print("[clean] warning: output.dir {0} is reached through a symbolic "
              "link; it is removed with the clean target instead of being "
              "kept (following the link would delete unrelated files)".format(
                  display_path(log_dir, cfg["root"])))
    return None


def _reached_through_links(path, target):
    """判断从 ``path`` 走到 ``target`` 是否需要穿过链接/重解析点。

    保留子树时只要路径上有一层是符号链接/junction，递归保留就会跟到链接
    目标去，删除那里不属于清理目标的文件。这类目标不保留（打印/日志都比
    删错内容次要）；``target`` 本身是链接时同样返回 True。

    Args:
        path (str): 清理目标（已确认 ``target`` 位于其内）。
        target (str): 期望保留的路径。

    Returns:
        bool: 路径上（含 ``target`` 本身）存在链接时返回 True。
    """
    relative = os.path.relpath(target, path)
    if relative == os.curdir:
        return False
    current = path
    for part in relative.split(os.sep):
        current = os.path.join(current, part)
        if is_link(current):
            return True
    return False


def _lock_file_to_preserve(cfg, path):
    """返回 clean 目标内必须保留的项目锁文件。

    ``[output].dir`` 正好等于清理目标时整个日志目录会被删除，其中包括本进程
    正在持有的 ``.cxx-ci.lock``：POSIX 上 unlink 只让旧 inode 的锁失效，第二
    个实例会在同一路径新建锁文件并成功加锁，项目级互斥形同虚设；Windows 上
    删除仍被本进程打开的文件直接失败，clean 阶段报错退出。这里把锁文件留在
    删除范围之外，其余内容照常清理。

    Args:
        cfg (dict): 完整配置。
        path (str): clean 候选路径。

    Returns:
        str | None: 位于 ``path`` 内且需要保留的锁文件；不需要时返回 None。
    """
    log_dir = (cfg.get("output") or {}).get("dir")
    if not log_dir or is_link(path) or not os.path.isdir(path):
        return None
    lock_path = lock_path_for(log_dir)
    if not os.path.lexists(lock_path):
        return None
    if not is_within(path, lock_path):
        return None
    if _reached_through_links(path, lock_path):
        return None
    return lock_path


def _execute_clean(cfg):
    """删除配置指定的清理目标。

    这是唯一一个不是"执行命令"的阶段（删除用 ``common.fs.remove_tree``，
    跨平台且不依赖 shell）。``clean_targets`` 是加载期校验过的模式串，这里
    在执行前重新展开 glob：门禁等步骤可能在加载之后生成新文件，加载期冻结
    的列表会漏删。

    Args:
        cfg (dict): 完整配置。

    Returns:
        bool: 全部删除成功返回 True。
    """
    patterns = list(cfg["clean_targets"])
    if not patterns:
        print("[clean] nothing to remove")
        return True
    sources, allowed = _clean_scope(cfg)
    removed = 0
    seen = set()
    for pattern in patterns:
        display = display_path(pattern, cfg["root"])
        try:
            candidates = expand_clean_targets(
                [pattern], cfg["root"], sources, allowed)
        except ConfigError as exc:
            # 加载之后才出现的匹配（例如 glob 命中了新生成的符号链接）越过
            # 安全边界：按 clean 阶段失败处理，不能删也不能静默跳过。
            print("[clean] error: {0}".format(exc))
            return False
        if not candidates:
            print("[clean] skip {0} ({1})".format(
                display, "no matches" if has_glob(pattern) else "missing"))
            continue
        for path in candidates:
            key = path_key(path)
            if key in seen:
                continue
            seen.add(key)
            item = display_path(path, cfg["root"])
            keep = _log_dir_to_preserve(cfg, path, warn=True)
            keep_label = "log dir"
            if keep is None:
                # 日志目录正好等于清理目标时整目录删除，但正在持有的项目锁
                # 必须留下，否则同一项目的第二个实例能立刻拿到新锁。
                keep = _lock_file_to_preserve(cfg, path)
                keep_label = "lock file"
            try:
                if keep is not None:
                    _remove_tree_keeping(path, keep)
                else:
                    _remove_entry(path)
            except OSError as exc:
                print("[clean] cannot remove {0}: {1}".format(item, exc))
                return False
            if keep is not None:
                print("[clean] removed {0} (kept {1} {2})".format(
                    item, keep_label, display_path(keep, cfg["root"])))
            else:
                print("[clean] removed {0}".format(item))
            removed += 1
    print("[clean] removed {0} path(s)".format(removed))
    return True


def _execute_configure(cfg, env):
    """逐个单元执行 configure，每步之前才建它自己的构建目录。

    Args:
        cfg (dict): 完整配置。
        env (dict): 环境变量。

    Returns:
        bool: 全部成功返回 True。

    Raises:
        StageError: 构建目录无法创建。
    """
    units = {unit.label: unit for unit in build_units(cfg)}
    for step in plan_configure(cfg):
        unit = units[step.label.split(":", 1)[0]]
        build = unit.build_dir
        try:
            # exist_ok：目录可能刚被并发实例或上游脚本建好；把这种
            # "已存在"当成建目录失败会给出误导性的报错。
            os.makedirs(build, exist_ok=True)
        except OSError as exc:
            raise StageError(
                "cannot create build dir {0}: {1}".format(build, exc))
        if not _run_steps("configure", cfg, env, [step]):
            return False
    return True


def run_stage(name, cfg, env, jobs, dry_run=False):
    """执行（或在 dry-run 时只显示）一个阶段。

    统一处理准备、建目录、环境变量、逐条执行、stop-on-first-failure、日志
    前缀与 dry-run 显示；各阶段差异只体现在 :func:`prepare_stage`、
    :func:`_execute_clean` 与 :func:`_execute_configure` 的简单分支里。

    Args:
        name (str): 阶段名，必须是 :data:`STAGE_NAMES` 之一。
        cfg (dict): 完整配置。
        env (dict): 进入本阶段时的环境变量。
        jobs (int): 并行度。
        dry_run (bool): 为 True 时只打印计划，不执行命令、不建目录、不删除。

    Returns:
        bool: 全部成功返回 True。

    Raises:
        StageError: 运行期前提不满足。
        ValueError: 阶段名未知。
    """
    if name not in STAGE_NAMES:
        raise ValueError("unknown stage: {0}".format(name))
    if dry_run:
        for line in describe_stage(name, cfg, jobs):
            print("[dry-run] {0}".format(line))
        return True
    if name == "clean":
        return _execute_clean(cfg)
    env = prepare_stage(name, cfg, env, jobs)
    if name == "configure":
        return _execute_configure(cfg, env)
    return _run_steps(
        name, cfg, env, _plan(name, cfg, jobs, required=(name == "test")),
        fail_on_no_tests=(name == "test"
                          and cfg["test"]["framework"] == "ctest"))
