#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仓库统一测试入口：discover + 统计 + 非零退出。

规范要求 CI 不能只看退出码：这里显式打印 tests/failures/errors/skipped，
skipped 非 0 时给出 WARN 行，便于门禁单独解析。
"""

import os
import sys
import unittest


def main():
    """运行全量测试并返回退出码。

    Returns:
        int: 0 全部通过；1 有 failures/errors。
    """
    tests_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(tests_dir)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    suite = unittest.TestLoader().discover(
        tests_dir, top_level_dir=repo_root)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    skipped = len(result.skipped)
    print("TEST-RESULT tests={0} failures={1} errors={2} skipped={3}".format(
        result.testsRun, len(result.failures), len(result.errors), skipped))
    if skipped:
        print("TEST-WARN skipped={0}（skip 只允许平台不适用，门禁必须单独解析）".format(
            skipped))
    if result.failures or result.errors:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
