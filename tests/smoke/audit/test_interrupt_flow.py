# -*- coding: utf-8 -*-
"""冒烟：Ctrl-C 中断流程（python -m cxx_tools.audit 干净退出 130）。"""

import json
import os
import signal
import subprocess
import sys
import time
import unittest

from tests.support.bootstrap import subprocess_env

from tests.support.audit.fakes import write_fake_python_tool
from tests.support.audit.project import write_text
from tests.support.audit.project import temp_project

BODY = """
[project]
name = "interrupt"
root = "."
build_system = "cmake"
project_file = "CMakeLists.txt"

[tidy]
[compat]
[asan]
[debug]

[cpd]
dirs = ["src"]
report = "reports/cpd.txt"
"""

TIDY_BODY = """
[project]
name = "interrupt"
root = "."
build_system = "cmake"
project_file = "CMakeLists.txt"
jobs = 3

[tidy]
compile_commands = "compile_commands.json"

[compat]
[asan]
[debug]

[cpd]
dirs = ["src"]
"""

@unittest.skipIf(os.name == "nt",
                 "Windows 没有 POSIX 的进程内 SIGINT 语义，中断由控制台事件处理")
class TestInterruptFlow(unittest.TestCase):
    """收到 SIGINT 时打印一行提示并退出 130。"""

    def test_python_dash_m_exits_130_on_sigint(self):
        with temp_project() as root:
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
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace")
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

    def test_tidy_parallel_interrupt_cancels_running_tools(self):
        # 并行 clang-tidy 运行期间按一次 Ctrl-C：不能等最慢的任务结束，
        # 在跑的子进程要被收掉（bug-hunt P2-5）。
        with temp_project() as root:
            write_text(root / "audit.toml", TIDY_BODY)
            markers = root / "markers"
            markers.mkdir()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_python_tool(
                bin_dir, "clang-tidy",
                "import os, pathlib, time\n"
                "markers = pathlib.Path({0!r})\n"
                "(markers / ('started-' + str(os.getpid()))).touch()\n"
                "time.sleep(30)\n"
                "(markers / ('finished-' + str(os.getpid()))).touch()\n"
                .format(str(markers)))
            entries = []
            for name in ("a", "b", "c"):
                source = root / "src" / (name + ".cpp")
                write_text(source, "int {0}() {{ return 0; }}\n".format(name))
                entries.append({
                    "directory": str(root),
                    "file": str(source),
                    "command": "c++ -c {0}".format(source),
                })
            write_text(root / "compile_commands.json", json.dumps(entries))
            env = subprocess_env()
            env["PATH"] = str(bin_dir)
            proc = subprocess.Popen(
                [sys.executable, "-m", "cxx_tools.audit", "-c", "audit.toml",
                 "tidy"],
                cwd=str(root), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace")
            elapsed = 0.0
            try:
                deadline = time.monotonic() + 20
                while (len(list(markers.glob("started-*"))) < 3
                       and time.monotonic() < deadline):
                    time.sleep(0.02)
                self.assertEqual(
                    len(list(markers.glob("started-*"))), 3,
                    "并行 clang-tidy 未全部启动，无法验证中断取消")
                started = time.monotonic()
                proc.send_signal(signal.SIGINT)
                stdout, stderr = proc.communicate(timeout=25)
                elapsed = time.monotonic() - started
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate(timeout=30)
            finished = list(markers.glob("finished-*"))
        self.assertEqual(proc.returncode, 130)
        self.assertIn("[cxx-audit] interrupted", stdout)
        self.assertNotIn("Traceback", stderr)
        # 不取消时 fake clang-tidy 要 sleep 30s；取消后应在数秒内退出。
        self.assertLess(elapsed, 8)
        self.assertEqual(finished, [], "中断后仍有 clang-tidy 跑完")


if __name__ == "__main__":
    unittest.main()
