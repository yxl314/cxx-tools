# -*- coding: utf-8 -*-
"""``cxx_tools.common.text`` 的单元测试：带省略号的截断契约。"""

import unittest

from cxx_tools.common.text import ELLIPSIS, truncate


class TestTruncate(unittest.TestCase):
    """截断的长度预算与省略号占位。"""

    def test_short_text_is_returned_unchanged(self):
        self.assertEqual("abc", truncate("abc", 3))
        self.assertEqual("", truncate("", 0))

    def test_long_text_fits_limit_including_ellipsis(self):
        text = "x" * 200
        result = truncate(text, 160)
        self.assertEqual(160, len(result))
        self.assertTrue(result.endswith(ELLIPSIS))
        self.assertEqual("x" * (160 - len(ELLIPSIS)) + ELLIPSIS, result)

    def test_rstrip_avoids_trailing_space_before_ellipsis(self):
        result = truncate("abc " + "x" * 200, 10, rstrip=True)
        self.assertEqual(10, len(result))
        self.assertTrue(result.endswith(ELLIPSIS))
        self.assertNotIn(" " + ELLIPSIS, result)

    def test_short_limit_that_cannot_hold_ellipsis_is_rejected(self):
        with self.assertRaises(ValueError):
            truncate("abcdef", 2)


if __name__ == "__main__":
    unittest.main()
