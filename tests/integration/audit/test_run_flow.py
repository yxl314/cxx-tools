# -*- coding: utf-8 -*-
"""集成：程序运行生命周期（钩子、超时与进程树收尾）。"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.checks.lifecycle import run_lifecycle
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.process import EXIT_TIMEOUT


class TestRunFlow(unittest.TestCase):
    """run_lifecycle 的复合流程。"""

    def _env(self):
        """返回完整进程环境。

        ``run_lifecycle`` 的 env 参数是"完整运行环境"（产品侧由 run_env()
        从 os.environ 构造，包含 SystemRoot 等系统变量）；本组用例校验的是
        生命周期机制，不是空环境语义。Windows + CPython 3.8 的
        ``subprocess.Popen(env={})`` 会抛 ``[WinError 87]``，因此传完整环境。
        """
        return dict(os.environ)

    def test_run_lifecycle_timeout_returns_124(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = SimpleNamespace(project=SimpleNamespace(root=root))
            report = root / "reports" / "run.txt"
            result = run_lifecycle(
                cfg, [sys.executable, "-c", "import time; time.sleep(10)"],
                self._env(), report, 1, 0, 1, 1, [], [], [])
        self.assertEqual(result.returncode, EXIT_TIMEOUT)

    def test_terminate_process_tree_kills_grandchild(self):
        # 子进程拉起孙进程；收尾必须连孙进程一起收掉（先等孙进程就绪，再收尾，
        # 不用固定 sleep 同步）。
        from cxx_tools.common import host
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            survived = root / "survived"
            ready = root / "grandchild-ready"
            grandchild = root / "grandchild.py"
            grandchild.write_text(
                "import pathlib, time\n"
                "pathlib.Path({0!r}).touch()\n"
                "time.sleep(1.5)\n"
                "pathlib.Path({1!r}).touch()\n".format(str(ready),
                                                       str(survived)),
                encoding="utf-8")
            child = root / "child.py"
            child.write_text(
                "import subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, {0!r}])\n"
                "time.sleep(60)\n".format(str(grandchild)),
                encoding="utf-8")
            proc = subprocess.Popen(
                [sys.executable, str(child)],
                cwd=str(root), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **host.new_process_group_kwargs())
            try:
                deadline = time.monotonic() + 15
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(ready.exists(), "孙进程未就绪，无法验证收尾")
                host.terminate_process_tree(proc, 2)
                proc.wait(timeout=5)
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline and not survived.exists():
                    time.sleep(0.05)
                self.assertFalse(survived.exists(), "孙进程存活，进程树未收掉")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)

    def test_pre_hook_failure_raises_build_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = SimpleNamespace(project=SimpleNamespace(root=root))
            report = root / "reports" / "run.txt"
            with self.assertRaises(BuildError):
                run_lifecycle(cfg, [sys.executable, "-c", "pass"],
                              self._env(), report, 5, 0, 1, 1, [], ["exit 7"],
                              [])

    def test_real_command_returns_zero_and_writes_stdout_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = SimpleNamespace(project=SimpleNamespace(root=root))
            report = root / "reports" / "run.txt"
            result = run_lifecycle(
                cfg, [sys.executable, "-c", "print('ok')"], self._env(),
                report, 10, 0, 1, 1, [], [], [])
            self.assertEqual(result.returncode, 0)
            self.assertTrue(
                (root / "reports" / "run-stdout.log").is_file())


if __name__ == "__main__":
    unittest.main()
