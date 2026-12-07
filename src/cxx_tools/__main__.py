# -*- coding: utf-8 -*-
"""``cxx-tools`` 统一入口：按第一个参数分发给四个子工具。"""

import importlib
import sys

from cxx_tools.common import host

USAGE = """用法: cxx-tools <command> [args...]

command:
  ci           构建/测试流水线（也可直接运行 cxx-ci）
  standardize  排版与风格处理（也可直接运行 cxx-standardize）
  audit        兼容性/静态/动态审计（也可直接运行 cxx-audit）
  pkg          构建与打包（也可直接运行 cxx-pkg）

用 ``cxx-tools <command> --help`` 查看对应工具的参数。
"""

# 四个子工具的命令行入口都只有 ``main`` 一个：包 ``__init__`` 不保留第二层
# 入口包装，因此这里必须指向 ``<tool>.cli``，不能指向包本身。
COMMANDS = {
    "ci": "cxx_tools.ci.cli",
    "standardize": "cxx_tools.standardize.cli",
    "audit": "cxx_tools.audit.cli",
    "pkg": "cxx_tools.pkg.cli",
}


def main(argv=None):
    """运行统一入口。

    与四个子工具入口一样先收口 Windows stdio：系统 ANSI 代码页非 UTF-8 且
    stdout/stderr 被重定向（管道/文件/CI 日志）时，直接写含中文的用法/错误
    提示会抛 ``UnicodeEncodeError`` traceback；无参用法还会退化成
    ``\\uXXXX`` 转义串。所有 ``cxx-tools`` 入口（``--help``、无参、未知命令）
    都在写输出之前完成 reconfigure。

    Args:
        argv (list[str] | None): 参数列表；None 表示进程参数。

    Returns:
        int: 子工具退出码；用法错误 2；用户中断 130。
    """
    host.configure_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        # 漏给子命令属于用法错误：提示走 stderr，避免被管道/重定向当成正常输出。
        sys.stderr.write(USAGE)
        return 2
    if args[0] in ("-h", "--help"):
        sys.stdout.write(USAGE)
        return 0
    if args[0] in ("-V", "--version"):
        from cxx_tools import __version__
        sys.stdout.write("cxx-tools %s\n" % __version__)
        return 0
    name = args[0]
    if name not in COMMANDS:
        sys.stderr.write("cxx-tools: unknown command %r\n" % name)
        return 2
    module = importlib.import_module(COMMANDS[name])
    try:
        return module.main(args[1:])
    except KeyboardInterrupt:
        sys.stdout.write("\n[cxx-tools] interrupted\n")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
