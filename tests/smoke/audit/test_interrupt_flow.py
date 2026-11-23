# -*- coding: utf-8 -*-
"""冒烟：Ctrl-C 中断流程（python -m cxx_tools.audit 干净退出 130）。"""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup, subprocess_env

setup()

from tests.support.audit.fakes import write_fake_python_tool
from tests.support.audit.project import prepare_project, write_text

BODY = """
[project]
name = "interrupt"
root = "."
build_system = "cmake"
project_file = "CMakeLists.txt"

[tidy]
enabled = false
[compat]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false

[cpd]
enabled = true
dirs = ["src"]
report = "reports/cpd.txt"
"""


@unittest.skipIf(os.name == "nt",
                 "Windows 没有 POSIX 的进程内 SIGINT 语义，中断由控制台事件处理")
class TestInterruptFlow(unittest.TestCase):
    """收到 SIGINT 时打印一行提示并退出 130。"""

    def test_python_dash_m_exits_130_on_sigint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "audit.toml", BODY)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = root / "pmd-started"
            write_fake_python_tool(
                bin_dir, "pmd",
                "import pathlib, time\n"
                "pathlib.Path({0!r}).touch()\n"
                "time.sleep(30)\n".format(str(marker)))
            env = subprocess_env()
            env["PATH"] = str(bin_dir)
            proc = subprocess.Popen(
                [sys.executable, "-m", "cxx_tools.audit", "-c", "audit.toml", "cpd"],
                cwd=str(root), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 15
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(marker.exists(), "检查未进入运行期，无法验证中断")
                proc.send_signal(signal.SIGINT)
                stdout, stderr = proc.communicate(timeout=30)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130)
        self.assertIn("[cxx-audit] interrupted", stdout)
        self.assertNotIn("Traceback", stderr)


if __name__ == "__main__":
    unittest.main()
