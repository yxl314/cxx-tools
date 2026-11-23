# -*- coding: utf-8 -*-
"""``tools/quality.py`` 命令行接口的单元测试。"""

import json
from pathlib import Path
import sys
import tempfile
import unittest


from tests.support.quality_gate import load_tool

quality = load_tool("quality")


class TestQualityCli(unittest.TestCase):
    """帮助、子命令与 JSON 输出。"""

    def test_help_exits_zero(self):
        """--help 以 0 退出。"""
        with self.assertRaises(SystemExit) as raised:
            quality.main(["--help"])
        self.assertEqual(0, raised.exception.code)

    def test_unknown_subcommand_is_usage_error(self):
        """未知子命令是用法错误（退出码 2）。"""
        with self.assertRaises(SystemExit) as raised:
            quality.main(["nope"])
        self.assertEqual(2, raised.exception.code)

    def test_all_subcommand_is_not_offered(self):
        """文档不再宣传 all；它不再是合法子命令（argparse 用法错误）。"""
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                quality.main(["all"])
        self.assertEqual(2, caught.exception.code)

    def test_arch_json_output_is_valid(self):
        """arch --json 写出可解析的违规列表。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "arch.json")
            code = quality.main(["arch", "--json", path])
            with open(path, encoding="utf-8") as stream:
                data = json.load(stream)
        self.assertEqual(0, code)
        self.assertEqual([], data["violations"])


if __name__ == "__main__":
    unittest.main()
