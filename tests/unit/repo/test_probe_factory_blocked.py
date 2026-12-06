# -*- coding: utf-8 -*-
"""探针工厂的 BLOCKED 归类。

外部工具"名字能被 which 找到、实际却启动不了"（典型是 Windows 上的
shim/PATHEXT 差异）属于环境不具备，必须记 BLOCKED；不能混成产品失败。
"""

import unittest
from unittest import mock

from cxx_tools.common.process import CommandResult
from tests.support import probe_factory


def _probe_result(returncode, output=""):
    """构造一条探针执行结果。"""
    return CommandResult(command=["make", "--version"],
                         returncode=returncode, stdout=output, stderr="",
                         duration_sec=0.0)


class TestProbeBlocked(unittest.TestCase):
    """rc=127 记 BLOCKED，其余返回码仍按 checker 判定。"""

    def _run_probe(self, result):
        """执行一个 make 探针用例。

        Args:
            result (CommandResult): 要伪造的执行结果。
        """
        spec = {
            "name": "DemoProbe",
            "test": "test_demo",
            "argv": lambda: ["make", "--version"],
            "needs": "make",
            "doc": "demo",
        }
        case = probe_factory.make_probe_case(spec)
        instance = case("test_demo")
        with mock.patch("shutil.which", return_value="/fake/make"), \
                mock.patch.object(probe_factory, "run_command",
                                  return_value=result):
            instance.test_demo()

    def test_command_missing_is_blocked(self):
        """可执行文件启动不了 → BLOCKED（环境不具备）。"""
        with self.assertRaises(AssertionError) as ctx:
            self._run_probe(_probe_result(127))
        self.assertIn("BLOCKED:", str(ctx.exception))

    def test_successful_probe_passes(self):
        """正常返回 0 且输出非空 → 用例通过。"""
        self._run_probe(_probe_result(0, "GNU Make 4.4.1"))

    def test_other_failure_stays_failure(self):
        """非 127 的失败仍是真实失败，不得被归成 BLOCKED。"""
        with self.assertRaises(AssertionError) as ctx:
            self._run_probe(_probe_result(2, "boom"))
        self.assertNotIn("BLOCKED:", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
