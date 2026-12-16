# -*- coding: utf-8 -*-
"""``cxx_tools.common.preflight`` 的单元测试：工具探测与平台候选提示。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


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
        with mock.patch("cxx_tools.common.preflight.which",
                        return_value="/usr/bin/cmake"):
            self.assertEqual("cmake", preflight.require_tool("cmake", "cmake"))

    def test_missing_bare_name_raises_config_error(self):
        with mock.patch("cxx_tools.common.preflight.which",
                        return_value=None):
            with self.assertRaises(ConfigError) as raised:
                preflight.require_tool("cmake", "cmake tool")
        self.assertIn("cmake tool not found: cmake", str(raised.exception))

    def test_windows_make_missing_adds_candidate_hint(self):
        with mock.patch("cxx_tools.common.preflight.which",
                        return_value=None), \
                mock.patch("cxx_tools.common.preflight.host.is_windows",
                           return_value=True):
            with self.assertRaises(ConfigError) as raised:
                preflight.require_tool("make", "build tool")
        message = str(raised.exception)
        self.assertIn("checked", message)
        self.assertIn("mingw32-make", message)

    def test_windows_qmake_missing_lists_candidates(self):
        with mock.patch("cxx_tools.common.preflight.which",
                        return_value=None), \
                mock.patch("cxx_tools.common.preflight.host.is_windows",
                           return_value=True):
            with self.assertRaises(ConfigError) as raised:
                preflight.require_tool("qmake5", "qmake tool")
        message = str(raised.exception)
        self.assertIn("qmake6", message)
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

    def test_windows_absolute_path_resolves_exe_suffix(self):
        """Windows 上绝对路径按 CreateProcess 语义补 ``.exe``。

        ``CreateProcess`` 在文件名没有扩展名时自动补 ``.exe``：配置里写
        ``C:/Qt/6.12/mingw_64/bin/qmake`` 与实际文件 ``qmake.exe`` 等价。
        裸命令名的探测走 ``shutil.which``（按 PATHEXT 补后缀），绝对路径分支
        若只做 ``isfile`` 会把这种合法配置误报成"工具不存在"。
        """
        name = "C:/Qt/6.12/mingw_64/bin/qmake"

        def fake_isfile(value):
            return os.path.normcase(str(value)).endswith(".exe")

        with mock.patch("cxx_tools.common.preflight.host.is_windows",
                        return_value=True), \
                mock.patch("cxx_tools.common.preflight.os.path.isfile",
                           side_effect=fake_isfile), \
                mock.patch("cxx_tools.common.preflight.os.access",
                           return_value=True):
            self.assertEqual(name, preflight.require_tool(name, "qmake"))
            # 带其它扩展名的绝对路径不按 .exe 猜测（CreateProcess 也不补）。
            with self.assertRaises(ConfigError):
                preflight.require_tool("C:/tools/build.cmd", "gate tool")

    def test_empty_name_raises(self):
        with self.assertRaises(ConfigError) as raised:
            preflight.require_tool("", "tool")
        self.assertIn("is empty", str(raised.exception))

    def test_custom_error_class_is_used(self):
        class OwnError(Exception):
            """调用方自定义错误类型。"""

        with mock.patch("cxx_tools.common.preflight.which",
                        return_value=None):
            with self.assertRaises(OwnError):
                preflight.require_tool("x", "tool", error_cls=OwnError)

    def test_env_path_is_used_for_lookup(self):
        """传入 env 时用其中的 PATH 探测（供 CI 使用合并后的 PATH）。"""
        with mock.patch("cxx_tools.common.preflight.which",
                        return_value="/opt/tools/cmake") as which:
            self.assertEqual(
                "cmake",
                preflight.require_tool("cmake", "cmake",
                                       env={"PATH": "/opt/tools"}))
        which.assert_called_once_with("cmake", path="/opt/tools")

    def test_default_env_keeps_process_path(self):
        """env 为 None 时沿用进程环境（保持原有的 ``which(name)`` 调用形状）。"""
        with mock.patch("cxx_tools.common.preflight.which",
                        return_value="/usr/bin/cmake") as which:
            preflight.require_tool("cmake", "cmake")
        which.assert_called_once_with("cmake")

    def test_windows_path_key_is_case_insensitive(self):
        """Windows 上合并环境里的 ``Path`` 键也要当成 PATH。"""
        with mock.patch("cxx_tools.common.preflight.which",
                        return_value="C:/tools/cmake.exe") as which, \
                mock.patch("cxx_tools.common.preflight.host.is_windows",
                           return_value=True):
            preflight.require_tool("cmake", "cmake",
                                   env={"Path": "C:/tools"})
        which.assert_called_once_with("cmake", path="C:/tools")

    def test_env_without_path_uses_platform_default(self):
        """env 没有 PATH 时按平台默认搜索路径探测，不能退回进程 PATH。

        执行期子进程拿到的是传入的稀疏环境：预检若用进程 PATH 找到工具，
        会放行一条实际跑不起来的命令（口径不一致）。
        """
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "cxx-env-only-tool"
            tool.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(str(tool), 0o755)
            process_path = tmp + os.pathsep + os.environ.get("PATH", "")
            with mock.patch.dict(os.environ, {"PATH": process_path}):
                with self.assertRaises(ConfigError):
                    preflight.require_tool("cxx-env-only-tool", "tool", env={})
                # PATH 显式为空字符串同样不能退回进程 PATH（执行期相对 cwd 查找）。
                with self.assertRaises(ConfigError):
                    preflight.require_tool(
                        "cxx-env-only-tool", "tool", env={"PATH": ""})

    @unittest.skipIf(os.name == "nt", "POSIX 可执行位用于构造假工具")
    def test_env_path_finds_tool_only_in_that_directory(self):
        """工具只在 env 的 PATH 里时也能探测到（真实 which 行为）。"""
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "cxx-tool"
            tool.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(str(tool), 0o755)
            self.assertEqual(
                "cxx-tool",
                preflight.require_tool("cxx-tool", "tool",
                                       env={"PATH": tmp}))
            missing = os.path.join(tempfile.gettempdir(),
                                   "no-such-dir-for-cxx-tools")
            with self.assertRaises(ConfigError):
                preflight.require_tool("cxx-tool", "tool",
                                       env={"PATH": missing})


class TestWindowsAbsoluteToolSuffix(unittest.TestCase):
    """Windows 绝对路径按可执行后缀/PATHEXT 判定（V14 回归）。

    Windows 没有 POSIX 可执行位，``os.access(path, X_OK)`` 实际只等价于
    "存在"：旧实现会把 ``notes.txt`` 当成 ``clang-format``，直到执行才报错。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _require(self, name, env=None):
        """在假 Windows 宿主上调用 require_tool。"""
        manager = mock.patch("cxx_tools.common.preflight.host.is_windows",
                             return_value=True)
        manager.start()
        self.addCleanup(manager.stop)
        if env is not None:
            patcher = mock.patch.dict(os.environ, env)
            patcher.start()
            self.addCleanup(patcher.stop)
        return preflight.require_tool(str(name), "tool")

    def test_plain_txt_file_is_rejected(self):
        notes = self.root / "notes.txt"
        notes.write_text("not a tool", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._require(notes)

    def test_markdown_file_is_rejected(self):
        notes = self.root / "README.md"
        notes.write_text("# readme", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self._require(notes)

    def test_extensionless_path_completes_exe_suffix(self):
        tool = self.root / "qmake"
        tool.write_text("", encoding="utf-8")
        (self.root / "qmake.exe").write_text("", encoding="utf-8")
        self.assertEqual(str(tool), self._require(tool))

    def test_cmd_and_bat_are_executable_tools(self):
        for name in ("build.cmd", "build.bat", "build.com"):
            with self.subTest(name=name):
                path = self.root / name
                path.write_text("", encoding="utf-8")
                self.assertEqual(str(path), self._require(path))

    def test_pathext_custom_suffix_is_honored(self):
        """PATHEXT 里的自定义后缀与 which 口径一致。"""
        path = self.root / "cxx-tool.custom"
        path.write_text("", encoding="utf-8")
        self.assertEqual(
            str(path), self._require(path, env={"PATHEXT": ".CUSTOM;.EXE"}))


if __name__ == "__main__":
    unittest.main()
