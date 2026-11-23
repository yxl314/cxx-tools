# -*- coding: utf-8 -*-
"""两个包共有的平台层断言（mixin）。

``ci_tool.host`` 与 ``standardize_tool.host`` 是两份独立实现，但平台分叉的
对外行为相同；这里只放断言，不定义替身（替身在 ``tests/support/fakes.py``）。
"""

from unittest import mock

from .fakes import FakeWhich, FakeWindowsHost


class PlatformFacadeChecks(object):
    """平台门面的共用断言；子类提供 ``host_module``。"""

    host_module = None

    def test_is_windows_follows_os_name(self):
        with FakeWindowsHost(self.host_module, True):
            self.assertTrue(self.host_module.is_windows())
        with FakeWindowsHost(self.host_module, False):
            self.assertFalse(self.host_module.is_windows())

    def test_path_sep(self):
        with FakeWindowsHost(self.host_module, True):
            self.assertEqual(self.host_module.path_sep(), "\\")
        with FakeWindowsHost(self.host_module, False):
            self.assertEqual(self.host_module.path_sep(), "/")

    def test_default_make_posix(self):
        with FakeWindowsHost(self.host_module, False), mock.patch(
                "shutil.which", side_effect=FakeWhich("mingw32-make")):
            self.assertEqual(self.host_module.default_make(), "make")

    def test_default_make_windows_prefers_mingw32_make(self):
        with FakeWindowsHost(self.host_module, True), mock.patch(
                "shutil.which", side_effect=FakeWhich("mingw32-make")):
            self.assertEqual(self.host_module.default_make(), "mingw32-make")

    def test_default_make_windows_falls_back_to_nmake(self):
        with FakeWindowsHost(self.host_module, True), mock.patch(
                "shutil.which", return_value=None):
            self.assertEqual(self.host_module.default_make(), "nmake")

    def test_default_qmake_posix(self):
        with FakeWindowsHost(self.host_module, False), mock.patch(
                "shutil.which", side_effect=FakeWhich("qmake6")):
            self.assertEqual(self.host_module.default_qmake(), "qmake")


class _RecordingStream(object):
    """记录 reconfigure 调用的假文本流。"""

    def __init__(self):
        self.calls = []

    def reconfigure(self, **kwargs):
        self.calls.append(kwargs)


class StdioChecks(object):
    """Windows 上 stdio 切 UTF-8 的共用断言；子类提供 ``host_module``。"""

    host_module = None

    def test_configure_stdio_windows_reconfigures_utf8(self):
        out, err = _RecordingStream(), _RecordingStream()
        with FakeWindowsHost(self.host_module, True), \
                mock.patch.object(self.host_module.sys, "stdout", out), \
                mock.patch.object(self.host_module.sys, "stderr", err):
            self.host_module.configure_stdio()
        for stream in (out, err):
            self.assertEqual(
                stream.calls, [{"encoding": "utf-8", "errors": "replace"}])

    def test_configure_stdio_posix_keeps_original_streams(self):
        out, err = _RecordingStream(), _RecordingStream()
        with FakeWindowsHost(self.host_module, False), \
                mock.patch.object(self.host_module.sys, "stdout", out), \
                mock.patch.object(self.host_module.sys, "stderr", err):
            self.host_module.configure_stdio()
        self.assertEqual(out.calls, [])
        self.assertEqual(err.calls, [])


class DecodeOutputChecks(object):
    """子进程输出解码的共用断言；子类提供 ``host_module``。"""

    host_module = None

    def test_utf8_is_preferred(self):
        with FakeWindowsHost(self.host_module, True), mock.patch.object(
                self.host_module, "preferred_encoding", return_value="cp936"):
            self.assertEqual(
                self.host_module.decode_output("中文诊断".encode("utf-8")),
                "中文诊断")

    def test_posix_invalid_bytes_are_replaced(self):
        with FakeWindowsHost(self.host_module, False):
            self.assertEqual(
                self.host_module.decode_output(b"\xff"), "\ufffd")

    def test_empty_output(self):
        self.assertEqual(self.host_module.decode_output(None), "")
        self.assertEqual(self.host_module.decode_output(b""), "")
