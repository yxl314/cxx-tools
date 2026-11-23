# -*- coding: utf-8 -*-
"""``cxx_tools.common.compile_db`` 原生数据库生成与 make 工具名的用例。"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.common import host
from cxx_tools.common.compile_db import (generate_native_database,
                                         load_entries, make_tool_name)
from cxx_tools.common.process import CommandResult
from tests.support.audit.project import temp_project


def _result(stdout="", returncode=0, stderr=""):
    """构造一次 ``make -n -B`` 的替身结果。"""
    return CommandResult(["make", "-n", "-B"], returncode, stdout, stderr, 0.0)


class TestGenerateNativeDatabase(unittest.TestCase):
    """执行 make 干跑、解析并写出原生数据库。"""

    def _run(self, build_dir, result):
        """返回记录 ``run`` 调用参数的桩函数。"""
        calls = []

        def run(command, cwd=None):
            calls.append((command, cwd))
            return result

        return run, calls

    def test_strict_mode_writes_parsed_database(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, calls = self._run(
                build_dir, _result("g++ -c ../src/a.cpp\n"))
            generated = generate_native_database(
                "make", build_dir, run, root)
            self.assertTrue(generated.ok)
            self.assertEqual(generated.error, "")
            self.assertEqual(len(generated.entries), 1)
            self.assertEqual(generated.database,
                             build_dir / "compile_commands.json")
            self.assertEqual(load_entries(generated.database),
                             generated.entries)
        self.assertEqual(calls, [(["make", "-n", "-B"], build_dir)])

    def test_loose_mode_keeps_source_spelling(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, _calls = self._run(
                build_dir, _result("g++ -c -o a.o src/a.cpp\n"))
            generated = generate_native_database(
                "make", build_dir, run, root, mode="loose")
        self.assertTrue(generated.ok)
        self.assertEqual(generated.entries[0]["file"], "src/a.cpp")

    def test_command_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_dir = Path(tmp)
            run, _calls = self._run(
                build_dir, _result("make: *** No targets.\n", returncode=2,
                                   stderr="make: *** No targets.\n"))
            generated = generate_native_database("make", build_dir, run)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "command")

    def test_empty_output_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_dir = Path(tmp)
            run, _calls = self._run(build_dir, _result(""))
            generated = generate_native_database("make", build_dir, run)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "empty")

    def test_write_failure_is_reported(self):
        with temp_project() as root:
            build_dir = root / "build"
            build_dir.mkdir()
            run, _calls = self._run(
                build_dir, _result("g++ -c ../src/a.cpp\n"))
            with mock.patch(
                    "cxx_tools.common.compile_db.generate.write_database",
                    side_effect=OSError("disk full")):
                generated = generate_native_database(
                    "make", build_dir, run, root)
        self.assertFalse(generated.ok)
        self.assertEqual(generated.error, "write")
        self.assertEqual(generated.detail, "disk full")
        self.assertEqual(len(generated.entries), 1)


class TestMakeToolName(unittest.TestCase):
    """本平台实际使用的 make 工具名。"""

    def test_posix_default_keeps_make(self):
        with mock.patch.object(host, "is_windows", return_value=False):
            self.assertEqual(make_tool_name("make"), "make")

    def test_explicit_name_is_kept(self):
        with mock.patch.object(host, "is_windows", return_value=True):
            self.assertEqual(make_tool_name("ninja"), "ninja")

    def test_windows_default_resolves_platform_make(self):
        with mock.patch.object(host, "is_windows", return_value=True), \
                mock.patch.object(host, "default_make",
                                  return_value="mingw32-make"):
            self.assertEqual(make_tool_name("make"), "mingw32-make")


if __name__ == "__main__":
    unittest.main()
