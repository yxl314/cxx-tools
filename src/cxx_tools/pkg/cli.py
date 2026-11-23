# -*- coding: utf-8 -*-
"""cxx_tools.pkg 命令行入口的内部实现。

CLI 是进程边界，不是库的使用者：它需要在加载配置之前打开 ``--log-file``、
把用户可读结果与工具日志分开输出，因此直接使用 ``common.log`` 的日志
设施。安装后由 ``cxx-pkg`` 控制台脚本转发到本模块的 ``main``，库的公开
API 不因 CLI 需要而扩大。

本模块内部使用，不属于公开 API。
"""

import argparse

from ..common.cli import (DEFAULT_JOBS, add_config_argument,
                          add_jobs_argument, add_version_argument, run_main,
                          validate_jobs)

from . import Config, ConfigError, Packager, PackError, __version__
from ..common.log import (close_log_file, configure as _configure_log,
                          emit, error, set_log_file)

# 进程被 Ctrl-C 中断时的退出码（POSIX 惯例：128 + SIGINT）。
__all__ = ["main"]


def _build_parser():
    """创建命令行参数解析器。

    Returns:
        argparse.ArgumentParser: 已配置参数的命令行解析器。
    """
    parser = argparse.ArgumentParser(
        prog="cxx-pkg",
        description="cxx-pkg: build and package CMake/qmake C++ projects")
    add_config_argument(parser, "cxx_pkg.toml",
                        "TOML config file (default: cxx_pkg.toml)")
    parser.add_argument("--format", action="append", default=[],
                        help="override output formats, repeatable")
    parser.add_argument("--no-build", action="store_true",
                        help="do not build; use [build] binary")
    parser.add_argument("--quiet", action="store_true",
                        help="only print warnings and errors")
    add_jobs_argument(parser, DEFAULT_JOBS,
                      "parallel build jobs (default: %d)" % DEFAULT_JOBS)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check-config", action="store_true",
                        help="validate configuration and tools without building "
                             "(does not run cmake configure)")
    action.add_argument("--dry-run", action="store_true",
                        help="validate configuration and print the packaging plan")
    action.add_argument("--list", action="store_true",
                        help="build staging (same build, dependency and Qt "
                             "deployment work as a real run) and print the "
                             "manifest without writing packages")
    parser.add_argument("--keep-work", action="store_true",
                        help="keep .cxx_pkg-work after success and failure")
    parser.add_argument("--log-file", default=None,
                        help="write full command output to this file")
    add_version_argument(parser, "cxx-pkg", __version__)
    return parser


def _main(argv=None):
    """执行一次命令行调用（不含入口层收口）。

    Args:
        argv (list[str]): 可选的参数列表；默认使用进程参数。

    Returns:
        int: 成功返回 0，打包失败返回 1，配置或用法错误返回 2，用户中断
            返回 130。
    """
    _configure_log("[cxx-pkg]")
    parser = _build_parser()
    args = parser.parse_args(argv)
    validate_jobs(parser, args.jobs)
    jobs = args.jobs or DEFAULT_JOBS
    try:
        set_log_file(args.log_file)
        config = Config(args.config)
        formats = args.format or None
        packager = Packager(config, formats=formats, no_build=args.no_build,
                            quiet=args.quiet, jobs=jobs,
                            keep_work=args.keep_work)
        if args.check_config:
            packager.check_config()
            emit("[cxx-pkg] check-config: ok\n")
            return 0
        if args.dry_run:
            packager.check_config()
            packager.plan()
            return 0
        if args.list:
            packager.list_package()
            return 0
        packager.run()
        return 0
    except ConfigError as exc:
        error(str(exc))
        return 2
    except PackError as exc:
        error(str(exc))
        return 1
    except OSError as exc:
        # 门面已把文件系统错误收敛为 PackError；这里只兜住输出流等边界错误，
        # 保证不打印 traceback。按运行期失败归类。
        error(str(exc))
        return 1
    finally:
        close_log_file()


def main(argv=None):
    """命令行入口，返回进程退出码。

    入口层契约（Windows stdio 与 Ctrl-C → 130）统一由
    :func:`cxx_tools.common.cli.run_main` 收口；工作目录由 Packager 的收尾
    逻辑按 ``--keep-work`` 处理。

    Args:
        argv (list[str] | None): 参数列表；None 表示使用进程参数。

    Returns:
        int: 成功 0、打包失败 1、配置/用法错误 2、用户中断 130。
    """
    return run_main(_main, argv, "[cxx-pkg]")
