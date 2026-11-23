# -*- coding: utf-8 -*-
"""``cxx_tools.common.host`` 的单元测试。

合并前 ci / standardize / audit / pkg 各有一份 host 模块与各自的测试；现在
平台层只有这一份实现，本文件是它唯一的测试入口：平台门面、输出解码、
进程组原语、环境合并与文件权限。
"""

import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import host
from tests.support.audit.fakes import FakeProc, StubbornProc

HOST = "cxx_tools.common.host"


def _windows_only():
    """返回让 host.is_windows() 为 True 的补丁。"""
    return mock.patch(HOST + ".is_windows", return_value=True)


def _posix_only():
    """返回让 host.is_windows() 为 False 的补丁。"""
    return mock.patch(HOST + ".is_windows", return_value=False)


def _which(*names):
    """返回只让指定命令存在的 shutil.which 替身。"""
    def fake(candidate, *args, **kwargs):
        if candidate in names:
            return os.path.join("/fake/bin", candidate)
        return None
    return fake


class TestPlatformFacade(unittest.TestCase):
    """平台门面：判定、后缀、分隔符、默认工具、并行度与 stdio。"""

    def test_is_windows_matches_os_name(self):
        self.assertEqual(os.name == "nt", host.is_windows())
        self.assertIsInstance(host.is_windows(), bool)

    def test_path_sep(self):
        with _windows_only():
            self.assertEqual(host.path_sep(), "\\")
        with _posix_only():
            self.assertEqual(host.path_sep(), "/")

    def test_exe_suffix(self):
        with _windows_only():
            self.assertEqual(host.exe_suffix(), ".exe")
        with _posix_only():
            self.assertEqual(host.exe_suffix(), "")

    def test_default_make_posix(self):
        with _posix_only(), mock.patch(HOST + ".shutil.which",
                                       side_effect=_which("mingw32-make")):
            self.assertEqual(host.default_make(), "make")

    def test_default_make_windows_prefers_mingw32_make(self):
        with _windows_only(), mock.patch(
                HOST + ".shutil.which", side_effect=_which("mingw32-make")):
            self.assertEqual(host.default_make(), "mingw32-make")

    def test_default_make_windows_falls_back_to_make_then_nmake(self):
        with _windows_only(), mock.patch(
                HOST + ".shutil.which", side_effect=_which("make")):
            self.assertEqual(host.default_make(), "make")
        with _windows_only(), mock.patch(
                HOST + ".shutil.which", return_value=None):
            self.assertEqual(host.default_make(), "nmake")

    def test_default_qmake_posix(self):
        with _posix_only(), mock.patch(HOST + ".shutil.which",
                                       side_effect=_which("qmake6")):
            self.assertEqual(host.default_qmake(), "qmake")

    def test_default_qmake_windows_probes_candidates(self):
        with _windows_only(), mock.patch(
                HOST + ".shutil.which", side_effect=_which("qmake-qt5")):
            self.assertEqual(host.default_qmake(), "qmake-qt5")
        with _windows_only(), mock.patch(
                HOST + ".shutil.which", side_effect=_which("qmake")):
            self.assertEqual(host.default_qmake(), "qmake")
        with _windows_only(), mock.patch(
                HOST + ".shutil.which", return_value=None):
            self.assertEqual(host.default_qmake(), "qmake6")

    def test_default_jobs_positive_and_falls_back_to_four(self):
        self.assertGreaterEqual(host.default_jobs(), 1)
        with mock.patch("os.cpu_count", return_value=None):
            self.assertEqual(host.default_jobs(), 4)

    def test_is_executable_windows_ignores_posix_bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.txt"
            path.write_bytes(b"")
            os.chmod(str(path), 0o644)
            with _windows_only():
                self.assertTrue(host.is_executable(str(path)))

    def test_configure_stdio_windows_reconfigures_utf8(self):
        class Stream(object):
            """记录 reconfigure 调用的假文本流。"""

            def __init__(self):
                self.calls = []

            def reconfigure(self, **kwargs):
                self.calls.append(kwargs)

        out, err = Stream(), Stream()
        with _windows_only(), \
                mock.patch.object(host.sys, "stdout", out), \
                mock.patch.object(host.sys, "stderr", err):
            host.configure_stdio()
        for stream in (out, err):
            self.assertEqual(
                stream.calls, [{"encoding": "utf-8", "errors": "replace"}])

    def test_configure_stdio_posix_keeps_original_streams(self):
        class Stream(object):
            """记录 reconfigure 调用的假文本流。"""

            def __init__(self):
                self.calls = []

            def reconfigure(self, **kwargs):
                self.calls.append(kwargs)

        out, err = Stream(), Stream()
        with _posix_only(), \
                mock.patch.object(host.sys, "stdout", out), \
                mock.patch.object(host.sys, "stderr", err):
            host.configure_stdio()
        self.assertEqual(out.calls, [])
        self.assertEqual(err.calls, [])

    def test_preferred_encoding_is_non_empty(self):
        self.assertTrue(host.preferred_encoding())

    def test_preferred_encoding_falls_back_to_utf8(self):
        with mock.patch("locale.getpreferredencoding", return_value=""):
            self.assertEqual(host.preferred_encoding(), "utf-8")


class TestDecodeOutput(unittest.TestCase):
    """子进程输出解码：逐行 UTF-8 优先，Windows 再试本机编码。"""

    def test_utf8_is_preferred(self):
        with _windows_only(), mock.patch.object(
                host, "preferred_encoding", return_value="cp936"):
            self.assertEqual(
                host.decode_output("中文诊断".encode("utf-8")), "中文诊断")

    def test_posix_invalid_bytes_are_replaced(self):
        with _posix_only():
            self.assertEqual(host.decode_output(b"\xff"), "\ufffd")

    def test_empty_output(self):
        self.assertEqual(host.decode_output(None), "")
        self.assertEqual(host.decode_output(b""), "")


class TestProcessPrimitives(unittest.TestCase):
    """Shell 包装、进程组标记与进程树收尾。"""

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

    def test_terminate_process_tree_windows_uses_taskkill(self):
        proc = FakeProc()
        calls = []

        def fake_run(command, **kwargs):
            """记录 taskkill 调用。"""
            calls.append(command)
            return SimpleNamespace(returncode=0)

        with _windows_only(), mock.patch(HOST + ".subprocess.run",
                                         side_effect=fake_run):
            host.terminate_process_tree(proc, 2)
        self.assertEqual(calls, [["taskkill", "/T", "/F", "/PID", "4242"]])
        self.assertEqual(proc.waits, [2])

    def test_terminate_process_tree_windows_missing_taskkill_falls_back(self):
        proc = FakeProc()
        with _windows_only(), mock.patch(
                HOST + ".subprocess.run",
                side_effect=FileNotFoundError("taskkill")):
            host.terminate_process_tree(proc, 2)
        self.assertTrue(proc.terminated)
        self.assertFalse(proc.killed)

    def test_terminate_process_tree_windows_stubborn_process_is_killed(self):
        proc = StubbornProc()
        with _windows_only(), mock.patch(
                HOST + ".subprocess.run",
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
                mock.patch(HOST + ".os.getpgid", return_value=99), \
                mock.patch(HOST + ".os.killpg", side_effect=fake_killpg):
            host.terminate_process_tree(proc, 2)
        self.assertEqual([(99, signal.SIGTERM)], signals)
        self.assertFalse(proc.terminated)
        self.assertFalse(proc.killed)


class TestMergeEnv(unittest.TestCase):
    """环境变量合并的平台语义。"""

    def test_posix_keeps_exact_case(self):
        with _posix_only():
            merged = host.merge_env({"PATH": "old"}, {"Path": "new"})
        self.assertEqual(merged, {"PATH": "old", "Path": "new"})

    def test_windows_overrides_existing_key_case_insensitively(self):
        with _windows_only():
            merged = host.merge_env(
                {"PATH": "old", "HOME": "h"}, {"Path": "new"})
        self.assertEqual(merged, {"PATH": "new", "HOME": "h"})

    def test_windows_adds_new_keys_and_keeps_base(self):
        with _windows_only():
            merged = host.merge_env(
                {"PATH": "old"}, {"QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(merged["PATH"], "old")
        self.assertEqual(merged["QT_QPA_PLATFORM"], "offscreen")


class TestSetFileMode(unittest.TestCase):
    """文件权限位：Windows 容忍 chmod 失败，POSIX 严格。"""

    def test_windows_ignores_chmod_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_bytes(b"x")
            with _windows_only(), mock.patch(
                    "os.chmod", side_effect=OSError("not supported")):
                host.set_file_mode(str(target), 0o644)

    def test_posix_reports_chmod_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_bytes(b"x")
            with _posix_only(), mock.patch(
                    "os.chmod", side_effect=OSError("denied")):
                with self.assertRaises(OSError):
                    host.set_file_mode(str(target), 0o644)


if __name__ == "__main__":
    unittest.main()
