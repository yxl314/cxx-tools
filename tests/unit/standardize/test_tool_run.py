# -*- coding: utf-8 -*-
"""standardize_tool/tool_run 的单元测试。"""

from pathlib import Path
import sys
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.standardize import tool_run
from tests.support.ci.fakes import FakeProcess


class TestToolRun(unittest.TestCase):
    """子进程适配层的返回码与解码契约。"""

    def test_success_returns_exit_code_and_decoded_output(self):
        process = FakeProcess(returncode=0, stdout="中文".encode("utf-8"))
        with mock.patch("subprocess.Popen", return_value=process):
            code, stdout, _stderr = tool_run.run_tool(["fake"], ".", "输入")
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "中文")

    def test_non_utf8_output_is_replaced(self):
        process = FakeProcess(returncode=0, stdout=b"\xff\n")
        with mock.patch("subprocess.Popen", return_value=process):
            _code, stdout, _stderr = tool_run.run_tool(["fake"], ".")
        self.assertIn("\ufffd", stdout)

    def test_missing_command_reports_127_without_raising(self):
        with mock.patch("subprocess.Popen", side_effect=OSError("missing")):
            code, _stdout, stderr = tool_run.run_tool(["missing"], ".")
        self.assertEqual(code, 127)
        self.assertIn("cannot execute", stderr)


if __name__ == "__main__":
    unittest.main()
