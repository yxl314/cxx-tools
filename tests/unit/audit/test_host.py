# -*- coding: utf-8 -*-
"""``cxx_tools.audit.host`` 的单元测试。"""

import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit import host
from tests.support.audit.fakes import FakeProc, StubbornProc


def _windows_only():
    """返回让 host.is_windows() 为 True 的补丁。"""
    return mock.patch("cxx_tools.audit.host.is_windows", return_value=True)


def _posix_only():
    """返回让 host.is_windows() 为 False 的补丁。"""
    return mock.patch("cxx_tools.audit.host.is_windows", return_value=False)


class TestHost(unittest.TestCase):
    """平台判定、命令构造与进程树收尾。"""

    def test_exe_suffix_windows_returns_exe(self):
        with _windows_only():
            self.assertEqual(host.exe_suffix(), ".exe")

    def test_exe_suffix_posix_returns_empty(self):
        with _posix_only():
            self.assertEqual(host.exe_suffix(), "")

    def test_shell_invocation_posix_returns_sh_list(self):
        with _posix_only():
            self.assertEqual(host.shell_invocation("echo hi"),
                             (["/bin/sh", "-c", "echo hi"], False))

    def test_shell_invocation_windows_returns_string_shell(self):
        with _windows_only():
            self.assertEqual(host.shell_invocation('echo "a b"'),
                             ('echo "a b"', True))

    def test_new_process_group_kwargs_posix_uses_start_new_session(self):
        with _posix_only():
            self.assertEqual(host.new_process_group_kwargs(),
                             {"start_new_session": True})

    def test_new_process_group_kwargs_windows_uses_creationflags(self):
        with _windows_only():
            kwargs = host.new_process_group_kwargs()
        self.assertEqual(set(kwargs), {"creationflags"})
        self.assertIsInstance(kwargs["creationflags"], int)

    def test_taskkill_command_formats_pid(self):
        self.assertEqual(host.taskkill_command(4321),
                         ["taskkill", "/T", "/F", "/PID", "4321"])

    def test_default_make_posix_returns_make(self):
        with _posix_only(), mock.patch(
                "cxx_tools.audit.host.shutil.which",
                side_effect=lambda name: "/usr/bin/mingw32-make"):
            self.assertEqual(host.default_make(), "make")

    def test_default_make_windows_prefers_first_candidate(self):
        def fake_which(name):
            """只提供 mingw32-make。"""
            if name == "mingw32-make":
                return r"C:\msys64\ucrt64\bin\mingw32-make.exe"
            return None

        with _windows_only(), mock.patch("cxx_tools.audit.host.shutil.which",
                                         side_effect=fake_which):
            self.assertEqual(host.default_make(), "mingw32-make")

    def test_default_make_windows_falls_back_to_make_then_nmake(self):
        def only_make(name):
            """只提供 make。"""
            return r"C:\tools\make.exe" if name == "make" else None

        with _windows_only(), mock.patch("cxx_tools.audit.host.shutil.which",
                                         side_effect=only_make):
            self.assertEqual(host.default_make(), "make")
        with _windows_only(), mock.patch("cxx_tools.audit.host.shutil.which",
                                         return_value=None):
            self.assertEqual(host.default_make(), "nmake")

    def test_terminate_process_tree_windows_uses_taskkill(self):
        # taskkill /T /F /PID 是与 Windows 进程树收尾的对外契约。
        proc = FakeProc()
        calls = []

        def fake_run(command, **kwargs):
            """记录 taskkill 调用。"""
            calls.append(command)
            return SimpleNamespace(returncode=0)

        with _windows_only(), mock.patch("cxx_tools.audit.host.subprocess.run",
                                         side_effect=fake_run):
            host.terminate_process_tree(proc, 2)
        self.assertEqual(calls, [["taskkill", "/T", "/F", "/PID", "4242"]])
        self.assertEqual(proc.waits, [2])

    def test_terminate_process_tree_windows_missing_taskkill_falls_back(self):
        proc = FakeProc()
        with _windows_only(), mock.patch(
                "cxx_tools.audit.host.subprocess.run",
                side_effect=FileNotFoundError("taskkill")):
            host.terminate_process_tree(proc, 2)
        self.assertTrue(proc.terminated)
        self.assertFalse(proc.killed)

    def test_terminate_process_tree_windows_stubborn_process_is_killed(self):
        proc = StubbornProc()
        with _windows_only(), mock.patch(
                "cxx_tools.audit.host.subprocess.run",
                return_value=SimpleNamespace(returncode=0)):
            host.terminate_process_tree(proc, 2)
        self.assertTrue(proc.killed)
        self.assertEqual(len(proc.waits), 2)

    @unittest.skipIf(os.name == "nt",
                     "os.killpg 只在 POSIX 上存在，POSIX 分支在 Windows 上无法执行")
    def test_terminate_process_tree_posix_signals_process_group(self):
        proc = FakeProc()
        signals = []

        def fake_killpg(pgid, sig):
            """记录发给进程组的信号。"""
            signals.append((pgid, sig))

        with _posix_only(), \
             mock.patch("cxx_tools.audit.host.os.getpgid", return_value=99), \
             mock.patch("cxx_tools.audit.host.os.killpg", side_effect=fake_killpg):
            host.terminate_process_tree(proc, 2)
        self.assertEqual([(99, signal.SIGTERM)], signals)
        self.assertFalse(proc.terminated)
        self.assertFalse(proc.killed)



class TestMergeEnv(unittest.TestCase):
    """环境变量合并的平台语义（bug-hunt task-18）。"""

    def test_posix_is_case_sensitive(self):
        with _posix_only():
            merged = host.merge_env({"PATH": "a"}, {"Path": "b"})
        self.assertEqual(merged, {"PATH": "a", "Path": "b"})

    def test_windows_replaces_case_insensitive_key(self):
        with _windows_only():
            merged = host.merge_env(
                {"PATH": "a", "SystemRoot": "C:\\Windows"}, {"Path": "b"})
        self.assertEqual(merged, {"PATH": "b",
                                  "SystemRoot": "C:\\Windows"})

    def test_windows_adds_new_key(self):
        with _windows_only():
            merged = host.merge_env({"PATH": "a"}, {"EXTRA": "1"})
        self.assertEqual(merged["EXTRA"], "1")
        self.assertEqual(merged["PATH"], "a")

if __name__ == "__main__":
    unittest.main()
