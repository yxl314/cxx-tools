# -*- coding: utf-8 -*-
"""外部工具最小探针的工厂。

约定不变：一个外部边界一个探针，只验证"能启动/能连上"，不验证业务结果。
合并前每个工具一个文件（约 30 行的同构样板）；这里把样板收成一张表，**每个
表项仍生成独立的 TestCase 类**，因此 unittest 的 skip/BLOCKED 统计依旧按
工具分别可见，不会退化成 subTest 里的一条记录。
"""

import os
import shutil
import sys
import unittest

from cxx_tools.common.exit_codes import EXIT_COMMAND_MISSING
from cxx_tools.common.process import run_command
from tests.support.requirements import needs_any_tool, needs_tool


def _check_start(result):
    """默认断言：退出码 0 且输出非空（工具确实启动并响应）。"""
    return result.returncode == 0 and bool(result.output.strip())


def _check_code(result):
    """只断言退出码 0（部分工具的版本输出写到文件/需要额外参数）。"""
    return result.returncode == 0


_CHECKS = {"start": _check_start, "code": _check_code}


def make_probe_case(spec):
    """按表项生成一个探针 TestCase 类。

    Args:
        spec (dict): 表项，键含义：
            name (str): 类名，例如 ``CmakeProbe``。
            test (str): 测试方法名，例如 ``test_cmake_version``。
            argv (callable): 返回要执行的 argv 列表的零参函数。
            needs (str | None): 必需的工具名（与 ``any_of`` 二选一）。
            any_of (list[str] | None): 任一可用即可的工具名列表。
            platform (str | None): ``posix`` / ``windows`` / None（不区平台）。
            reason (str): 平台不适用时的跳过原因。
            check (str | callable): ``start`` / ``code`` / 自定义判定函数。
            doc (str): 用例 docstring。

    Returns:
        type: unittest.TestCase 子类。
    """
    mode = spec.get("check", "start")
    checker = _CHECKS.get(mode) if isinstance(mode, str) else mode
    any_of = spec.get("any_of")

    def test(self):
        """运行探针并断言边界可用。"""
        result = run_command(spec["argv"]())
        if result.returncode == EXIT_COMMAND_MISSING:
            # ``shutil.which`` 找到了名字、实际却启动不了（Windows 上的
            # shim/PATHEXT 差异）：这是环境不具备，不是产品缺陷，按 BLOCKED
            # 上报，由 tests/run.py 单独计数。
            raise AssertionError(
                "BLOCKED: probe command could not run: %r"
                % (spec["argv"](),))
        self.assertTrue(checker(result),
                        "probe failed: rc=%s output=%r"
                        % (result.returncode, result.output[:400]))

    test.__doc__ = spec.get("doc", "外部工具探针。")
    test.__name__ = spec["test"]
    if any_of:
        test = needs_any_tool(*any_of)(test)
    else:
        test = needs_tool(spec["needs"])(test)

    case = type(spec["name"], (unittest.TestCase,), {spec["test"]: test})
    case.__doc__ = spec.get("doc", "外部工具探针。")
    platform = spec.get("platform")
    if platform == "posix":
        case = unittest.skipIf(
            os.name == "nt", spec.get("reason", "平台不适用: 仅 POSIX"))(case)
    elif platform == "windows":
        case = unittest.skipUnless(
            os.name == "nt", spec.get("reason", "平台不适用: 仅 Windows"))(case)
    elif platform == "linux":
        case = unittest.skipUnless(
            sys.platform.startswith("linux"),
            spec.get("reason", "平台不适用: 仅 Linux"))(case)
    return case


def which_or_name(name):
    """返回 ``shutil.which`` 解析出的完整路径，找不到时退回命令名。

    Windows 上 pmd 等工具是 ``.bat`` 启动器：list 形式的 CreateProcess 不会按
    PATHEXT 查找，必须用解析后的完整路径。

    Args:
        name (str): 命令名。

    Returns:
        str: 完整路径或原名。
    """
    return shutil.which(name) or name


def compiledb_argv():
    """compiledb/bear 的探针命令（compiledb 没有 --version，用 --help）。

    Returns:
        list[str]: argv。
    """
    tool = shutil.which("compiledb") or shutil.which("bear")
    if os.path.basename(tool or "").lower().startswith("compiledb"):
        return [tool, "--help"]
    return [tool, "--version"]


def register(namespace, specs):
    """把表项注册进模块命名空间。

    Args:
        namespace (dict): 调用方的 ``globals()``。
        specs (list[dict]): 探针表项。
    """
    for spec in specs:
        namespace[spec["name"]] = make_probe_case(spec)
