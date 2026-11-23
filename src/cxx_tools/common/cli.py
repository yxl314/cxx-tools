# -*- coding: utf-8 -*-
"""命令行入口骨架：通用参数、退出码与 Ctrl-C 收口。

四个工具的参数表各不相同，但``-c/--config``、``--jobs``、``--version``、
``--check-config``/``--dry-run`` 这些通用项的声明方式、校验口径与中断行为
应该只有一份。参数文案（默认值、说明）仍由各工具传入，保证帮助输出不变。
"""

import sys

from . import host
from .exit_codes import EXIT_INTERRUPTED

# 四个工具的 --jobs 缺省并行度只在公共层定义一次：各工具的配置默认值、
# CLI 帮助与并行度回退都读它，避免同一个数字在三处各写一份。
DEFAULT_JOBS = 4


def add_version_argument(parser, prog, version):
    """注册 ``--version``。

    Args:
        parser (argparse.ArgumentParser): 解析器。
        prog (str): 命令名，例如 ``cxx-audit``。
        version (str): 版本号字符串。
    """
    parser.add_argument("--version", action="version",
                        version="%s %s" % (prog, version))


def add_config_argument(parser, default, help_text, metavar="CONFIG"):
    """注册 ``-c/--config``。

    Args:
        parser (argparse.ArgumentParser): 解析器。
        default (str | None): 默认配置文件。
        help_text (str): 帮助文本。
        metavar (str | None): 参数占位名；None 表示不显示。
    """
    parser.add_argument("-c", "--config", metavar=metavar, default=default,
                        help=help_text)


def add_jobs_argument(parser, default, help_text):
    """注册 ``--jobs``。

    Args:
        parser (argparse.ArgumentParser): 解析器。
        default (int | None): 默认并行度。
        help_text (str): 帮助文本。
    """
    parser.add_argument("--jobs", type=int, default=default, help=help_text)


def add_mode_arguments(parser, check_help, dry_help, exclusive=False):
    """注册 ``--check-config`` / ``--dry-run``。

    Args:
        parser (argparse.ArgumentParser): 解析器。
        check_help (str): ``--check-config`` 帮助文本。
        dry_help (str): ``--dry-run`` 帮助文本。
        exclusive (bool): True 时由 argparse 保证二者互斥；False 时解析阶段
            都接受，由调用方用 :func:`validate_mode` 给统一错误文案。
    """
    target = parser.add_mutually_exclusive_group() if exclusive else parser
    target.add_argument("--check-config", action="store_true",
                        help=check_help)
    target.add_argument("--dry-run", action="store_true", help=dry_help)


def validate_jobs(parser, jobs, message="--jobs must be >= 0"):
    """校验并行度。

    Args:
        parser (argparse.ArgumentParser): 解析器（用于抛用法错误）。
        jobs (int | None): 并行度；None 表示未显式指定。
        message (str): 用法错误文案。

    Raises:
        SystemExit: 并行度为负数（argparse 用法错误，退出码 2）。
    """
    if jobs is not None and jobs < 0:
        parser.error(message)


def validate_mode(parser, args,
                  message="--check-config and --dry-run cannot be used together"):
    """校验 ``--check-config`` 与 ``--dry-run`` 不冲突。

    Args:
        parser (argparse.ArgumentParser): 解析器。
        args (argparse.Namespace): 解析结果。
        message (str): 用法错误文案。

    Raises:
        SystemExit: 两个模式同时给出。
    """
    if getattr(args, "check_config", False) and getattr(args, "dry_run", False):
        parser.error(message)


def run_main(entry, argv=None, prefix="[cxx-tools]"):
    """运行子工具入口：Windows stdio 与 Ctrl-C 收口。

    Args:
        entry (callable): 子工具的 ``main`` 函数。
        argv (list[str] | None): 参数列表。
        prefix (str): 中断提示前缀，例如 ``[cxx-ci]``。

    Returns:
        int: 子工具退出码；用户中断返回 130。
    """
    host.configure_stdio()
    try:
        return entry(argv)
    except KeyboardInterrupt:
        sys.stdout.write("\n%s interrupted\n" % prefix)
        return EXIT_INTERRUPTED
