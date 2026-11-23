#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仓库统一测试入口：discover + 统计 + 非零退出。

规范要求 CI 不能只看退出码：这里显式打印 tests/failures/errors/skipped/
blocked。``BLOCKED``（环境缺必需工具）单独计数并不算通过：只有真实
failure/error 返回 1，仅剩 blocked 返回 3（与 ``tools/quality.py`` 的
BLOCKED 约定一致），便于 CI 区分"环境不具备"和"代码坏了"。
"""

import os
import sys
import unittest

BLOCKED_MARK = "BLOCKED:"


def classify_failures(failures):
    """把 unittest failures 拆成真实失败与 BLOCKED。

    ``needs_tool`` 包装的用例在工具缺失时抛 ``AssertionError("BLOCKED: ...")``，
    unittest 把它记进 failures。这里按约定标记分开计数，让门禁能机器判定。

    Args:
        failures (list): ``(test, traceback_text)`` 列表。

    Returns:
        tuple[int, int]: (真实失败数, blocked 数)。
    """
    blocked = sum(1 for _test, text in failures if BLOCKED_MARK in text)
    return len(failures) - blocked, blocked


def main():
    """运行全量测试并返回退出码。

    Returns:
        int: 0 全部通过；1 有 failures/errors；3 仅 blocked。
    """
    tests_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(tests_dir)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    suite = unittest.TestLoader().discover(
        tests_dir, top_level_dir=repo_root)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    skipped = len(result.skipped)
    failures, blocked = classify_failures(result.failures)
    print("TEST-RESULT tests={0} failures={1} errors={2} skipped={3} "
          "blocked={4}".format(result.testsRun, failures, len(result.errors),
                               skipped, blocked))
    if skipped:
        print("TEST-WARN skipped={0}（skip 只允许平台不适用，门禁必须单独解析）".format(
            skipped))
    if failures or result.errors:
        return 1
    if blocked:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
