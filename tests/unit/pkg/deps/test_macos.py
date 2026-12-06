# -*- coding: utf-8 -*-
"""Mach-O 依赖收集器的单元测试（合成 Mach-O + 替身命令端口）。"""

import struct
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from cxx_tools.pkg.deps.macho import (LC_LOAD_DYLIB, LC_RPATH,
                                      MH_EXECUTE)
from cxx_tools.pkg.deps.macos import (MachODependencyCollector,
                                      is_system_dylib)


class FakeConfig(object):
    """依赖收集器需要的最小配置替身。"""

    def __init__(self, lib_dirs=(), root=""):
        self._lib_dirs = list(lib_dirs)
        self.root = root

    def get_list(self, section, key):
        if key == "lib_dirs":
            return list(self._lib_dirs)
        return []

    def path(self, section, key, default=""):
        return default


class FakeCommands(object):
    """记录 install_name_tool 调用，不执行真实命令。"""

    def __init__(self):
        self.calls = []

    def run(self, command, cwd=None, env=None, check=True):
        self.calls.append(list(command))
        return 0, ""


def _command(payload, command=LC_LOAD_DYLIB):
    size = 8 + len(payload)
    padded = (size + 7) // 8 * 8
    return struct.pack("<II", command, padded) + payload + b"\0" * (
        padded - size)


def _dylib(name, command=LC_LOAD_DYLIB):
    return _command(struct.pack("<I", 24) + struct.pack("<III", 2, 0, 0) +
                    name.encode("utf-8") + b"\0", command)


def _rpath(value):
    return _command(struct.pack("<I", 12) + value.encode("utf-8") + b"\0",
                    LC_RPATH)


def _macho(commands, filetype=MH_EXECUTE):
    body = b"".join(commands)
    return (b"\xcf\xfa\xed\xfe" + struct.pack(
        "<IIIIIII", 0x01000007, 3, filetype, len(commands), len(body), 0, 0)
        + body)


class TestMacOSCollector(unittest.TestCase):
    """依赖解析、复制、install name 改写与系统库过滤。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.lib_dir = self.root / "frameworks"
        self.app = self.root / "app"
        self.app.write_bytes(_macho([
            _dylib("@rpath/libfoo.dylib"),
            _dylib("/usr/lib/libSystem.B.dylib"),
            _rpath("@executable_path/vendor"),
        ]))
        self.app.chmod(0o755)
        (self.root / "vendor").mkdir()
        self.foo = self.root / "vendor" / "libfoo.dylib"
        self.foo.write_bytes(_macho([
            _dylib("@rpath/libbar.dylib"),
            _rpath("@loader_path"),
        ], filetype=6))
        self.bar = self.root / "vendor" / "libbar.dylib"
        self.bar.write_bytes(_macho([], filetype=6))
        patcher = mock.patch(
            "cxx_tools.pkg.deps.macos.shutil.which",
            return_value="/fake/install_name_tool")
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def test_collect_bundles_non_system_dependencies(self):
        commands = FakeCommands()
        collector = MachODependencyCollector(
            FakeConfig(), str(self.lib_dir), str(self.app),
            commands=commands)
        collector.collect()
        self.assertEqual(collector.needed, {"libfoo.dylib", "libbar.dylib"})
        self.assertTrue((self.lib_dir / "libfoo.dylib").is_file())
        self.assertTrue((self.lib_dir / "libbar.dylib").is_file())
        joined = [" ".join(call) for call in commands.calls]
        self.assertTrue(any("-change @rpath/libfoo.dylib" in item
                            for item in joined), joined)
        self.assertTrue(any("-change @rpath/libbar.dylib" in item
                            for item in joined), joined)
        self.assertTrue(any("-id " in item for item in joined), joined)

    def test_loader_path_dependency_falls_back_to_origin_dir(self):
        """@loader_path 依赖在包内目录找不到时回看被复制库的原始目录。"""
        self.foo.write_bytes(_macho([
            _dylib("@loader_path/libbar.dylib"),
        ], filetype=6))
        commands = FakeCommands()
        collector = MachODependencyCollector(
            FakeConfig(), str(self.lib_dir), str(self.app),
            commands=commands)
        collector.collect()
        self.assertTrue((self.lib_dir / "libbar.dylib").is_file())
        self.assertEqual(collector.needed, {"libfoo.dylib", "libbar.dylib"})

    def test_loader_path_dependency_falls_back_to_config_lib_dirs(self):
        """@loader_path 依赖也会在配置的 lib_dirs 中搜索（与 @rpath 一致）。"""
        self.foo.write_bytes(_macho([
            _dylib("@loader_path/libthird.dylib"),
        ], filetype=6))
        third = self.root / "thirdparty"
        third.mkdir()
        (third / "libthird.dylib").write_bytes(_macho([], filetype=6))
        commands = FakeCommands()
        collector = MachODependencyCollector(
            FakeConfig(lib_dirs=[str(third)]), str(self.lib_dir),
            str(self.app), commands=commands)
        collector.collect()
        self.assertTrue((self.lib_dir / "libthird.dylib").is_file())

    def test_unresolved_dependency_raises(self):
        self.app.write_bytes(_macho([_dylib("@rpath/missing.dylib")]))
        collector = MachODependencyCollector(
            FakeConfig(), str(self.lib_dir), str(self.app),
            commands=FakeCommands())
        with self.assertRaisesRegex(Exception, "unresolved"):
            collector.collect()

    def test_app_bundle_uses_relative_frameworks_install_name(self):
        app = self.root / "Demo.app" / "Contents" / "MacOS" / "Demo"
        app.parent.mkdir(parents=True)
        frameworks = self.root / "Demo.app" / "Contents" / "Frameworks"
        app.write_bytes(_macho([
            _dylib("@rpath/libfoo.dylib"),
            _rpath("@executable_path/../Frameworks"),
            _rpath("@executable_path/../../../vendor"),
        ]))
        app.chmod(0o755)
        commands = FakeCommands()
        collector = MachODependencyCollector(
            FakeConfig(), str(frameworks), str(app),
            commands=commands)
        collector.collect()
        self.assertTrue((frameworks / "libfoo.dylib").is_file())
        joined = [" ".join(call) for call in commands.calls]
        self.assertTrue(any(
            "@loader_path/../Frameworks/libfoo.dylib" in item
            for item in joined), joined)

    def test_repeated_collect_path_does_not_repeat_id(self):
        commands = FakeCommands()
        collector = MachODependencyCollector(
            FakeConfig(), str(self.lib_dir), str(self.app),
            commands=commands)
        collector.collect()
        collector.collect_path(str(self.lib_dir / "libfoo.dylib"))
        ids = [call for call in commands.calls if "-id" in call]
        self.assertEqual(len(ids), 2, ids)

    def test_system_paths_are_detected(self):
        self.assertTrue(is_system_dylib("/usr/lib/libz.dylib"))
        self.assertTrue(is_system_dylib(
            "/System/Library/Frameworks/AppKit.framework/AppKit"))
        self.assertFalse(is_system_dylib("/opt/homebrew/lib/libz.dylib"))


if __name__ == "__main__":
    unittest.main()
