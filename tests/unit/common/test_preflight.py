# -*- coding: utf-8 -*-
"""``cxx_tools.common.preflight`` 的单元测试：工具探测与平台候选提示。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import preflight
from cxx_tools.common.errors import ConfigError


class TestToolBaseName(unittest.TestCase):
    """工具基名归一化。"""

    def test_strips_directory_and_exe_suffix(self):
        with mock.patch("cxx_tools.common.preflight.host.is_windows",
                        return_value=True):
            self.assertEqual("make", preflight.tool_base_name(r"C:\bin\MAKE.EXE"))

    def test_posix_keeps_name(self):
        with mock.patch("cxx_tools.common.preflight.host.is_windows",
                        return_value=False):
            self.assertEqual("qmake", preflight.tool_base_name("/opt/qt/bin/qmake"))


class TestRequireTool(unittest.TestCase):
    """存在性判断、错误文案与自定义错误类型。"""

    def test_found_bare_name_returns_name(self):
        with mock.patch("cxx_tools.common.preflight.find_tool",
                        return_value="/usr/bin/cmake"):
            self.assertEqual("cmake", preflight.require_tool("cmake", "cmake"))

    def test_missing_bare_name_raises_config_error(self):
        with mock.patch("cxx_tools.common.preflight.find_tool",
                        return_value=None):
            with self.assertRaises(ConfigError) as raised:
                preflight.require_tool("cmake", "cmake tool")
        self.assertIn("cmake tool not found: cmake", str(raised.exception))

    def test_windows_make_missing_adds_candidate_hint(self):
        with mock.patch("cxx_tools.common.preflight.find_tool",
                        return_value=None), \
                mock.patch("cxx_tools.common.preflight.host.is_windows",
                           return_value=True):
            with self.assertRaises(ConfigError) as raised:
                preflight.require_tool("make", "build tool")
        message = str(raised.exception)
        self.assertIn("checked", message)
        self.assertIn("mingw32-make", message)

    def test_windows_qmake_missing_mentions_alias(self):
        with mock.patch("cxx_tools.common.preflight.find_tool",
                        return_value=None), \
                mock.patch("cxx_tools.common.preflight.host.is_windows",
                           return_value=True):
            with self.assertRaises(ConfigError) as raised:
                preflight.require_tool("qmake5", "qmake tool")
        message = str(raised.exception)
        self.assertIn("Windows alias", message)
        self.assertIn("qmake-qt5", message)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 没有 POSIX 权限位，X_OK 语义不同")
    def test_absolute_path_must_be_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tool"
            path.write_text("x", encoding="utf-8")
            os.chmod(str(path), 0o644)
            with self.assertRaises(ConfigError):
                preflight.require_tool(str(path), "tool")
            os.chmod(str(path), 0o755)
            with mock.patch("cxx_tools.common.preflight.host.is_windows",
                            return_value=False):
                self.assertEqual(str(path),
                                 preflight.require_tool(str(path), "tool"))

    def test_empty_name_raises(self):
        with self.assertRaises(ConfigError) as raised:
            preflight.require_tool("", "tool")
        self.assertIn("is empty", str(raised.exception))

    def test_custom_error_class_is_used(self):
        class OwnError(Exception):
            """调用方自定义错误类型。"""

        with mock.patch("cxx_tools.common.preflight.find_tool",
                        return_value=None):
            with self.assertRaises(OwnError):
                preflight.require_tool("x", "tool", error_cls=OwnError)


if __name__ == "__main__":
    unittest.main()
