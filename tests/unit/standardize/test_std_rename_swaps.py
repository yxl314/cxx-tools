# -*- coding: utf-8 -*-
"""``rename_swaps`` 旧前缀 == 新前缀（仅启用 kind）的语义测试。

S5 的另一半：``rename_swaps`` 曾拒绝 ``old_prefix == new_prefix``，导致
"纯大小写/后缀规则"无法通过声明进入 apply 的 kind 轮次。现在允许该写法，
语义是"仅启用该 kind、不迁移前缀"；本文件锁定配置解析和终名换算两处的
配套行为（apply 轮次由 ``rename.driver`` 按声明顺序处理，其单测在
``test_rename.py``）。
"""

import os
import tempfile
import unittest
from pathlib import Path


from cxx_tools.standardize import config
from cxx_tools.standardize.rename.driver import _pass_kinds
from cxx_tools.standardize.rename.derived import marker_for
from cxx_tools.standardize.rename.edits import final_name


class _Fix(object):
    """最小的导出替换替身：``_pass_kinds`` 只读取 ``kind`` 字段。"""

    def __init__(self, kind):
        self.kind = kind


class TestIdenticalRenameSwaps(unittest.TestCase):
    """旧前缀 == 新前缀的配置解析与终名换算。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_cwd = os.getcwd()
        os.chdir(str(self.root))

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def _load(self, text):
        path = self.root / "standardize.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def test_config_accepts_identical_prefixes(self):
        cfg = self._load(
            '[standardize]\n'
            'rename_swaps = [["Function", "", ""], ["Member", "t_", "t_"]]\n')
        self.assertEqual(cfg["rename_swaps"],
                         [("Function", "", ""), ("Member", "t_", "t_")])

    def test_case_only_kind_strips_marker_and_keeps_name(self):
        """``["Function", "", ""]``：标记轮次只负责去标记，前缀不变。"""
        swaps = [("Function", "", "")]
        self.assertEqual(
            final_name(marker_for("Function") + "Compute", swaps), "Compute")
        # 大小写由 clang-tidy 的诊断名给出，终名换算不再额外改大小写。
        self.assertEqual(
            final_name(marker_for("Function") + "compute", swaps), "compute")

    def test_identical_non_empty_prefix_keeps_prefix(self):
        """``["Member", "t_", "t_"]``：去掉标记后前缀保持不变。"""
        swaps = [("Member", "t_", "t_")]
        self.assertEqual(
            final_name(marker_for("Member") + "t_value", swaps), "t_value")
        # 原本没有前缀的名字：换算后补上原前缀（保持终名以配置前缀为准）。
        self.assertEqual(
            final_name(marker_for("Member") + "value", swaps), "t_value")

    def test_declared_kind_keeps_priority_with_identical_swap(self):
        """声明了 old==new 的 kind 仍排在未声明 kind 之前。"""
        kinds = _pass_kinds(
            ["Function"], [_Fix("Member"), _Fix("Function")])
        self.assertEqual(kinds, ["Function", "Member"])


if __name__ == "__main__":
    unittest.main()
