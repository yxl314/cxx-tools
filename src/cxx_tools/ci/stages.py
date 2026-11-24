# -*- coding: utf-8 -*-
"""流水线阶段：四个纯 plan 函数与一个统一执行器。

每个阶段"要跑什么"由 ``plan_*`` 纯函数回答；能静态展开的阶段 dry-run 与
真实执行读同一份结果（test 的产物匹配需在执行期展开，dry-run 只显示模式
串）；"怎么跑"（准备目录/环境、逐条执行、失败策略、日志前缀）集中在
:func:`run_stage`，不再用阶段类与钩子方法区分。阶段差异只用简单分支表达：
clean 的删除、configure 的逐单元建目录、build 的运行期目录检查、test 的
环境准备与执行期可执行文件展开。
"""

import os
import shutil

from ..common import host

from .command import display_command, run_command
from cxx_tools.common.paths import display_path
from .errors import StageError
from .steps import (Step, as_command, build_units, command_executable,
                    expand_executables, unit_tool_names)
from ..common.buildtools import jobs_args


#: 阶段执行顺序，也是执行循环与 dry-run 的展示顺序。
STAGE_NAMES = ("clean", "configure", "build", "test")

#: 一条命令失败后中止本阶段的阶段。test 例外：CI 想一次看到全部失败用例。
_STOP_ON_FIRST_FAILURE = frozenset(("clean", "configure", "build"))


def plan_clean(cfg, jobs):
    """返回 clean 阶段的步骤。

    本阶段用 ``shutil`` 删除目标路径，不执行命令，因此步骤恒为空；要删除的
    路径由配置的 ``clean_targets`` 决定，见 :func:`describe_stage`。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度（本阶段不使用）。

    Returns:
        list: 恒为空列表。
    """
    return []


def plan_configure(cfg, jobs):
    """返回每个构建单元的 configure 命令。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度（configure 不使用）。

    Returns:
        list: :class:`Step` 列表。
    """
    steps = []
    for label, unit in build_units(cfg):
        if unit["build_system"] == "cmake":
            source = os.path.dirname(unit["project_file"])
            base = [cfg["tools"]["cmake"], source]
        else:
            base = [cfg["tools"]["qmake"], unit["project_file"]]
        steps.append(Step(
            label="{0}:configure".format(label),
            command=tuple(base + list(unit["configure_args"])),
            cwd=unit["build"],
            log_name="configure" if label == "main" else "configure-test",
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


def plan_build(cfg, jobs):
    """返回编译命令；自定义模式下就是那条脚本或命令。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。

    Returns:
        list: :class:`Step` 列表。
    """
    custom = _custom_build(cfg)
    if custom is not None:
        command, cwd = custom
        return [Step(label="build", command=command, cwd=cwd,
                     log_name="build", mode=cfg["output"]["build"])]
    steps = []
    for label, unit in build_units(cfg):
        args = list(unit["build_args"])
        if unit["build_system"] == "cmake":
            # 并行度交给 cmake 自己：--parallel 由 cmake 解释，不依赖生成器
            # 是不是 make 系。写 `-- -jN` 的话，VS/MSBuild 生成器会把 -jN
            # 当垃圾参数，而"能不能接 -jN"还得靠猜工具名。
            command = [cfg["tools"]["cmake"], "--build", "."]
            if jobs and jobs > 0:
                command.extend(["--parallel", str(jobs)])
            if args:
                # 用户参数按原生构建工具参数处理；已有 "--" 开头时原样接上。
                command.extend(args if args[0] == "--" else ["--"] + args)
            base = command
        else:
            # 纯 make 工程没有中间层，-jN 直接给 make；nmake 不认这个参数。
            base = [cfg["tools"]["make"]] + jobs_args(
                args, jobs, cfg["tools"]["make"])
        steps.append(Step(
            label="{0}:build".format(label),
            command=tuple(base),
            cwd=unit["build"],
            log_name="build" if label == "main" else "build-test",
            mode=cfg["output"]["build"]))
    return steps


def _test_steps(cfg, jobs, required):
    """构造测试步骤。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        required (bool): 为 True 时测试可执行文件必须已存在。

    Returns:
        list: :class:`Step` 列表。
    """
    test = cfg["test"]
    mode = cfg["output"]["test"]
    if test["framework"] == "ctest":
        command = [cfg["tools"]["ctest"], "--output-on-failure"]
        if jobs and jobs > 0:
            command.extend(["--parallel", str(jobs)])
        command.extend(test["args"])
        return [Step(label="test", command=tuple(command), cwd=test["cwd"],
                     log_name="test-ctest", mode=mode)]
    if test["framework"] in ("gtest", "qtest"):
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
    """返回测试命令。

    gtest/qtest 的可执行文件由 build 阶段产出，dry-run 时可能还不存在：此时
    按模式串显示，执行时再严格展开（同一个 :func:`_test_steps`，两种模式）。

    Args:
        cfg (dict): 完整配置。
        jobs (int): 并行度。

    Returns:
        list: :class:`Step` 列表。
    """
    return _test_steps(cfg, jobs, required=False)


def _plan(name, cfg, jobs, required=False):
    """按阶段名取计划；执行 test 时传 ``required=True`` 严格展开产物。

    Args:
        name (str): 阶段名。
        cfg (dict): 完整配置。
        jobs (int): 并行度。
        required (bool): 仅 test 使用：为 True 时可执行文件必须已存在。

    Returns:
        list: :class:`Step` 列表。

    Raises:
        ValueError: 阶段名未知。
    """
    if name == "clean":
        return plan_clean(cfg, jobs)
    if name == "configure":
        return plan_configure(cfg, jobs)
    if name == "build":
        return plan_build(cfg, jobs)
    if name == "test":
        if required:
            return _test_steps(cfg, jobs, required=True)
        return plan_test(cfg, jobs)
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
        if test["framework"] in ("gtest", "qtest"):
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
        for _label, unit in build_units(cfg):
            if not os.path.isdir(unit["build"]):
                raise StageError(
                    "build directory does not exist; run configure first: {0}"
                    .format(unit["build"]))
        return env
    if name == "test":
        test = cfg["test"]
        cwd = test["cwd"]
        if not os.path.isdir(cwd):
            raise StageError("test cwd does not exist: {0}".format(cwd))
        result = host.merge_env(env, test["env"])
        if test["framework"] == "qtest":
            result.setdefault("QT_QPA_PLATFORM", "offscreen")
        result["JOBS"] = str(jobs)
        return result
    return env


def describe_stage(name, cfg, jobs):
    """返回 dry-run 要打印的行。

    纯函数：不建目录、不改环境、不执行命令。clean 的 dry-run 显示要删除的
    对象，其余阶段显示 :func:`_plan` 的每条命令。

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
        return ["clean: {0}".format(
            ", ".join(display_path(path, cfg["root"]) for path in targets))]
    lines = []
    for step in _plan(name, cfg, jobs):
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


def _execute_clean(cfg):
    """删除配置指定的清理目标。

    这是唯一一个不是"执行命令"的阶段（删除用 shutil，跨平台且不依赖
    shell）；dry-run 与执行都读同一份 ``clean_targets``。

    Args:
        cfg (dict): 完整配置。

    Returns:
        bool: 全部删除成功返回 True。
    """
    targets = list(cfg["clean_targets"])
    if not targets:
        print("[clean] nothing to remove")
        return True
    removed = 0
    for path in targets:
        display = display_path(path, cfg["root"])
        if not os.path.lexists(path):
            print("[clean] skip {0} (missing)".format(display))
            continue
        try:
            if os.path.islink(path) or not os.path.isdir(path):
                os.remove(path)
            else:
                shutil.rmtree(path)
        except OSError as exc:
            print("[clean] cannot remove {0}: {1}".format(display, exc))
            return False
        print("[clean] removed {0}".format(display))
        removed += 1
    print("[clean] removed {0} path(s)".format(removed))
    return True


def _execute_configure(cfg, env, jobs):
    """逐个单元执行 configure，每步之前才建它自己的构建目录。

    Args:
        cfg (dict): 完整配置。
        env (dict): 环境变量。
        jobs (int): 并行度。

    Returns:
        bool: 全部成功返回 True。

    Raises:
        StageError: 构建目录无法创建。
    """
    units = dict(build_units(cfg))
    for step in plan_configure(cfg, jobs):
        unit = units["test_project" if step.label.startswith("test_project:")
                     else "main"]
        build = unit["build"]
        if not os.path.isdir(build):
            try:
                os.makedirs(build)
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
        return _execute_configure(cfg, env, jobs)
    return _run_steps(
        name, cfg, env, _plan(name, cfg, jobs, required=(name == "test")),
        fail_on_no_tests=(name == "test"
                          and cfg["test"]["framework"] == "ctest"))
