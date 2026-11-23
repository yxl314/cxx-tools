# -*- coding: utf-8 -*-
"""Ctrl-C 冒烟流程：SIGINT 干净退出（130）并清理工作目录。

用假 cmake 脚本制造"已启动但未结束"的状态，等待就绪标记（带截止时间）后
再发 SIGINT；子进程统一带超时，不使用固定 sleep 同步。
"""

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup, subprocess_env

setup()

from tests.support.pkg.fake_bin import write_fake_executable
from tests.support.pkg.fs import write_text
from tests.support.pkg.platform import posix_only

CLI = [sys.executable, "-m", "cxx_tools.pkg"]


@posix_only("SIGINT 语义仅 POSIX；假 cmake 脚本用 shell 编写")
class TestCliInterrupt(unittest.TestCase):
    """Ctrl-C 干净退出（130）并清理工作目录。"""

    def test_sigint_returns_130_and_removes_work_dir(self):
        """假 cmake 启动后发 SIGINT：退出码 130，无 traceback，无残留目录。"""
        tmp = tempfile.mkdtemp(prefix="cxx-pkg-sigint-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        source = os.path.join(tmp, "project")
        os.makedirs(source)
        write_text(os.path.join(source, "CMakeLists.txt"),
                   "cmake_minimum_required(VERSION 3.10)\n")
        started = os.path.join(tmp, "cmake-started")
        fake_bin = os.path.join(tmp, "bin")
        write_fake_executable(
            os.path.join(fake_bin, "cmake"),
            [": > '%s'" % started, "exec sleep 30"])
        config = write_text(
            os.path.join(tmp, "cxx_tools.pkg.toml"),
            '[project]\nname= "sigint"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\n\n[package]\nformats= "tar.gz"\n'
            'install_dir= "/opt/sigint"\n')
        env = subprocess_env()
        env["PATH"] = fake_bin + os.pathsep + env.get("PATH", "")
        process = subprocess.Popen(
            CLI + ["--config", config], cwd=tmp, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True)
        self.addCleanup(self._terminate, process)
        deadline = time.time() + 15
        while not os.path.exists(started) and time.time() < deadline:
            if process.poll() is not None:
                break
            time.sleep(0.02)
        self.assertTrue(os.path.exists(started), "fake cmake did not start")
        process.send_signal(signal.SIGINT)
        try:
            output, _error = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _error = process.communicate(timeout=10)
            self.fail("CLI did not exit after SIGINT")
        self.assertEqual(130, process.returncode, output)
        self.assertNotIn("Traceback", output)
        dist = os.path.join(tmp, "dist")
        leftovers = [name for name in os.listdir(dist)
                     if name.startswith(".cxx_tools.pkg-work-")] \
            if os.path.isdir(dist) else []
        self.assertEqual([], leftovers)

    @staticmethod
    def _terminate(process):
        """清理阶段确保子进程退出。"""
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)


if __name__ == "__main__":
    unittest.main()
