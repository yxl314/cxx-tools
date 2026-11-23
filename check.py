#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨平台门禁入口：依次运行 ci 流水线与 standardize 检查。

各工程的 POSIX ``check.sh`` 做两件事：按 ``all|ci|style`` 分派，并把多个阶段
的退出码合并成一个。本脚本用 Python 实现同样的分派与合并，Linux/macOS/Windows
都能直接运行，不需要 sh、``nproc`` 或 GNU 工具；仓库根的 ``check.sh`` 只是
调用本脚本的薄壳。

用法::

    python3 check.py [all|ci|style] [--root DIR] [--cxx-tools DIR] [--jobs N]
                     [--ci-config PATH] [--style-config PATH] [-- ARGS...]

``--jobs 0``（缺省）表示使用本机逻辑核数，代替 POSIX 的 ``nproc``。

``--ci-config`` / ``--style-config`` 分别把配置文件路径原样传给 ``cxx-ci``
与 ``cxx-standardize``；相对路径按 ``--root`` 解析，文件不存在时在使用前
以退出码 2 报错。``--`` 之后的参数原样追加到本次会执行的阶段命令（只跑
``ci``/``style`` 时只追加给对应工具；``all`` 时两个工具都会收到），适合
``-- --jobs 8`` 这类两个工具都支持的常用参数。

退出码：0 全部通过；1 有阶段失败；2 配置/用法错误（优先级高于 1）；
130 用户中断。
"""

import argparse
import os
import subprocess
import sys


# 两个工具在 cxx_tools 仓库里的包入口，相对仓库根目录。
CI_ENTRY = os.path.join("src", "cxx_tools", "ci", "__init__.py")
STYLE_ENTRY = os.path.join("src", "cxx_tools", "standardize", "__init__.py")

STAGES = ("all", "ci", "style")

# 与 common/exit_codes.py 的约定同值：130 = 用户中断。check.py 是仓库根的
# 独立入口，可能在定位到 cxx_tools 之前就用到它，所以这里保留一个入口级常量。
EXIT_INTERRUPTED = 130
# Windows 控制台 Ctrl-C 终止子进程时 GetExitCodeProcess 返回的状态码。
WINDOWS_CONTROL_C_EXIT = 3221225786  # 0xC000013A


def configure_stdio():
    """在 Windows 上把 stdout/stderr 切到 UTF-8。

    check.py 是独立入口，可能在定位到 cxx_tools 之前就打印中文错误信息；
    Windows 重定向输出时默认 locale 代码页编码不了中文会抛
    ``UnicodeEncodeError``。POSIX 保持原样。

    Returns:
        None
    """
    if os.name != "nt":
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def build_parser():
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器实例。
    """
    parser = argparse.ArgumentParser(
        prog="check.py",
        description="Run ci pipeline and standardize check for a project.")
    parser.add_argument(
        "stage", nargs="?", default="all", choices=STAGES,
        help="what to run (default: all)")
    parser.add_argument(
        "--root", default=os.getcwd(),
        help="project root that owns ci.toml/standardize.toml (default: cwd)")
    parser.add_argument(
        "--cxx-tools", default=None,
        help="path of the cxx_tools checkout (default: CXX_TOOLS_HOME, the "
             "script's own checkout, or ../cxx_tools next to the project)")
    parser.add_argument(
        "--jobs", type=int, default=0,
        help="parallel jobs (default: 0 = this machine's CPU count)")
    parser.add_argument(
        "--ci-config", default=None, metavar="PATH",
        help="ci.toml passed to cxx-ci (relative paths resolve against --root)")
    parser.add_argument(
        "--style-config", default=None, metavar="PATH",
        help="standardize.toml passed to cxx-standardize "
             "(relative paths resolve against --root)")
    return parser


def _default_jobs(cxx_tools):
    """返回默认并行度。

    优先复用平台层的 ``default_jobs()``（本机逻辑核数，代替 POSIX 的
    ``nproc``）；cxx_tools 目录不可用、版本较老或导入失败时退回标准库
    ``os.cpu_count()``，入口脚本不能因为导入失败打 traceback。

    Args:
        cxx_tools (str | None): cxx_tools 仓库根目录；未知时为 None。

    Returns:
        int: 并行度；拿不到核数时退回 4。
    """
    if cxx_tools is not None:
        src = os.path.join(cxx_tools, "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        try:
            from cxx_tools.common.host import default_jobs
        except Exception:
            pass
        else:
            return default_jobs()
    return os.cpu_count() or 4


def find_cxx_tools(explicit, root, script_dir):
    """定位 cxx_tools 仓库根目录。

    显式给定的 ``--cxx-tools`` 与 ``CXX_TOOLS_HOME`` 是权威值：给了但目录不对就
    直接报错，不静默回退到其它候选，否则用户会以为用的是自己指定的那一份。
    都没给时按脚本自己所在的 checkout（脚本就在仓库根时）、项目根的兄弟目录
    ``../cxx_tools`` 猜测——这样 ``check.py`` 既可以留在 cxx_tools 仓库里被直接
    调用，也可以随 ``check.sh`` 一起拷到消费工程根目录使用。

    Args:
        explicit (str | None): ``--cxx-tools`` 的值。
        root (str): 项目根目录。
        script_dir (str): 本脚本所在目录。

    Returns:
        str | None: 找到的 cxx_tools 根目录；找不到时为 None。
    """
    explicit = explicit or os.environ.get("CXX_TOOLS_HOME")
    if explicit:
        absolute = os.path.abspath(explicit)
        return absolute if _is_cxx_tools(absolute) else None
    for candidate in (script_dir, os.path.join(root, os.pardir, "cxx_tools")):
        absolute = os.path.abspath(candidate)
        if _is_cxx_tools(absolute):
            return absolute
    return None


def _is_cxx_tools(path):
    """判断目录是不是一个可用的 cxx_tools checkout。

    Args:
        path (str): 待判断的目录。

    Returns:
        bool: 两个工具入口都存在时返回 True。
    """
    return (os.path.isfile(os.path.join(path, CI_ENTRY))
            and os.path.isfile(os.path.join(path, STYLE_ENTRY)))


def stage_commands(stage, root, jobs, ci_config=None,
                   style_config=None, extra_args=None):
    """返回阶段对应的 ``(名字, 命令)`` 列表。

    Args:
        stage (str): ``all``、``ci`` 或 ``style``。
        root (str): 项目根目录。
        jobs (int): 并行度。
        ci_config (str | None): 传给 cxx-ci 的配置文件路径。
        style_config (str | None): 传给 cxx-standardize 的配置文件路径。
        extra_args (list[str] | None): ``--`` 之后的透传参数，追加到本次会
            执行的阶段命令末尾。

    Returns:
        list[tuple]: 每项 ``(阶段名, argv 列表)``，按执行顺序排列。
    """
    extra = list(extra_args or [])
    ci = [sys.executable, "-m", "cxx_tools.ci", "--jobs", str(jobs)]
    style = [sys.executable, "-m", "cxx_tools.standardize",
             "--check", "--root", root, "--jobs", str(jobs)]
    if ci_config:
        ci.extend(["--config", ci_config])
    if style_config:
        style.extend(["--config", style_config])
    ci.extend(extra)
    style.extend(extra)
    wanted = {"all": (("ci", ci), ("style", style)),
              "ci": (("ci", ci),),
              "style": (("style", style),)}[stage]
    return [(name, list(command)) for name, command in wanted]


def _split_passthrough(argv):
    """把 ``--`` 之后的参数拆出来，原样透传给阶段命令。

    Args:
        argv (list[str]): 完整参数列表。

    Returns:
        tuple[list[str], list[str]]: (argparse 参数, ``--`` 之后的参数)。
    """
    if "--" not in argv:
        return list(argv), []
    index = argv.index("--")
    return list(argv[:index]), list(argv[index + 1:])


def _resolve_config(value, root, label):
    """解析并校验 ``--ci-config`` / ``--style-config``。

    相对路径按 ``--root`` 解析（与两个工具读取配置的约定一致），提前检查
    文件存在，避免子工具各自报错、或其中一个阶段先跑完才失败。

    Args:
        value (str | None): 配置路径参数。
        root (str): 项目根目录（绝对路径）。
        label (str): 错误信息里的参数名。

    Returns:
        str | None: 绝对路径；未给出时 None。

    Raises:
        ValueError: 文件不存在。
    """
    if value is None:
        return None
    path = value if os.path.isabs(value) else os.path.abspath(
        os.path.join(root, value))
    if not os.path.isfile(path):
        raise ValueError("{0} not found: {1}".format(label, path))
    return path


def _stage_prefix(name):
    """返回阶段日志前缀：style 阶段实际调用 cxx-standardize。

    Args:
        name (str): 阶段名 ``ci`` 或 ``style``。

    Returns:
        str: 形如 ``[cxx-ci]`` / ``[cxx-standardize]`` 的前缀。
    """
    return "[cxx-standardize]" if name == "style" else "[cxx-ci]"


def run_stage(name, command, root, env=None):
    """运行一个阶段并把结果打到控制台。

    子进程直接继承控制台，构建输出实时可见；这里不捕获输出，避免长构建
    在管道里攒到最后才显示。

    Args:
        name (str): 阶段名，用于结果行。
        command (list): 要执行的命令。
        root (str): 子进程工作目录（也就是项目根目录）。
        env (dict | None): 子进程环境；需要注入 ``src`` 的 ``PYTHONPATH``。

    Returns:
        int: 子进程退出码；被信号/控制台中断杀死时返回 ``EXIT_INTERRUPTED``。
    """
    print("{0} {1}".format(_stage_prefix(name), " ".join(command)))
    sys.stdout.flush()
    code = subprocess.call(command, cwd=root, env=env)
    if code == 0:
        print("{0} {1}: ok".format(_stage_prefix(name), name))
        return code
    if code < 0 or code == WINDOWS_CONTROL_C_EXIT:
        # 子进程被信号/控制台中断杀死：按"用户中断"语义处理，不能把
        # "没跑完"误报成普通阶段失败。
        print("{0} {1}: interrupted (code={2})".format(
            _stage_prefix(name), name, code))
        return EXIT_INTERRUPTED
    print("{0} {1}: FAILED (rc={2})".format(
        _stage_prefix(name), name, code))
    return code


def merge_status(status, code):
    """把单个阶段的退出码合并进总体状态。

    配置/工具错误（2）比普通失败（1）更需要保留，不能被后续阶段覆盖；
    用户中断（130）由调用方直接作为最终退出码。

    Args:
        status (int): 当前累计状态（0/1/2）。
        code (int): 刚结束阶段的退出码。

    Returns:
        int: 新的累计状态。
    """
    if code == 0:
        return status
    if code == 2 or status == 2:
        return 2
    return 1


def main(argv=None):
    """命令行入口。

    Args:
        argv (list[str] | None): 参数列表；None 表示使用进程参数。

    Returns:
        int: 0 全部通过，1 有阶段失败，2 配置/用法错误，130 用户中断。
    """
    configure_stdio()
    parser = build_parser()
    argv, extra_args = _split_passthrough(
        sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)
    if args.jobs < 0:
        parser.error("--jobs must be >= 0")
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        sys.stderr.write("[cxx-ci] error: root is not a directory: {0}\n".format(
            root))
        return 2
    try:
        ci_config = _resolve_config(args.ci_config, root, "--ci-config")
        style_config = _resolve_config(
            args.style_config, root, "--style-config")
    except ValueError as exc:
        sys.stderr.write("[cxx-ci] error: {0}\n".format(exc))
        return 2
    script_dir = os.path.dirname(os.path.abspath(__file__))
    cxx_tools = find_cxx_tools(args.cxx_tools, root, script_dir)
    if cxx_tools is None:
        explicit = args.cxx_tools or os.environ.get("CXX_TOOLS_HOME")
        if explicit:
            sys.stderr.write(
                "[cxx-ci] error: explicit cxx_tools path is not a checkout "
                "(expected {0} and {1}): {2}\n".format(
                    CI_ENTRY, STYLE_ENTRY, explicit))
        else:
            sys.stderr.write(
                "[cxx-ci] error: cannot find cxx_tools checkout; use "
                "--cxx-tools or CXX_TOOLS_HOME\n")
        return 2
    jobs = args.jobs if args.jobs > 0 else _default_jobs(cxx_tools)
    print("[cxx-ci] project root: {0}".format(root))
    print("[cxx-ci] cxx_tools: {0}".format(cxx_tools))
    print("[cxx-ci] jobs: {0}".format(jobs))
    env = dict(os.environ)
    src = os.path.join(cxx_tools, "src")
    old = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src if not old else src + os.pathsep + old
    status = 0
    for name, command in stage_commands(
            args.stage, root, jobs, ci_config, style_config, extra_args):
        code = run_stage(name, command, root, env)
        if code == EXIT_INTERRUPTED:
            return EXIT_INTERRUPTED
        status = merge_status(status, code)
    if status == 0:
        print("[cxx-ci] passed")
    else:
        print("[cxx-ci] FAILED (rc={0})".format(status))
    return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stdout.write("\n[cxx-ci] interrupted\n")
        sys.exit(EXIT_INTERRUPTED)
