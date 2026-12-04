# -*- coding: utf-8 -*-
"""``cxx_tools.common.tools`` 的单元测试：候选命令探测。"""

import unittest
from unittest import mock


from cxx_tools.common import tools


class TestResolveTool(unittest.TestCase):
    """按候选顺序探测 PATH，只返回命中的路径。"""

    def test_returns_first_existing_candidate(self):
        calls = []

        def fake_which(name):
            """记录探测顺序，两个候选都可用。"""
            calls.append(name)
            return "/fake/" + name

        with mock.patch("cxx_tools.common.tools.which",
                        side_effect=fake_which):
            resolved = tools.resolve_tool(["c1", "c2"])
        self.assertEqual("/fake/c1", resolved)
        self.assertEqual(["c1"], calls)

    def test_skips_missing_candidates_until_first_hit(self):
        def fake_which(name):
            """只让第二个候选可用。"""
            return "/fake/c2" if name == "c2" else None

        with mock.patch("cxx_tools.common.tools.which",
                        side_effect=fake_which) as which:
            resolved = tools.resolve_tool(["c1", "c2", "c3"])
        self.assertEqual("/fake/c2", resolved)
        self.assertEqual([mock.call("c1"), mock.call("c2")],
                         which.call_args_list)

    def test_all_candidates_missing_returns_none(self):
        with mock.patch("cxx_tools.common.tools.which", return_value=None):
            self.assertIsNone(tools.resolve_tool(["c1", "c2"]))

    def test_empty_or_none_candidates_return_none(self):
        with mock.patch("cxx_tools.common.tools.which") as which:
            self.assertIsNone(tools.resolve_tool([]))
            self.assertIsNone(tools.resolve_tool(None))
        which.assert_not_called()

    def test_string_is_treated_as_single_candidate(self):
        with mock.patch("cxx_tools.common.tools.which",
                        return_value="/fake/clang-format") as which:
            self.assertEqual("/fake/clang-format",
                             tools.resolve_tool("clang-format"))
        which.assert_called_once_with("clang-format")

    def test_non_string_candidate_reports_tool_name(self):
        with self.assertRaises(TypeError) as raised:
            tools.resolve_tool([1], what="clang-tidy")
        self.assertIn("clang-tidy", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
