# -*- coding: utf-8 -*-
"""Mach-O 解析器的单元测试（用合成头，不依赖 macOS 工具链）。"""

import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support.pkg.macho import build_fat_macho

from cxx_tools.pkg.deps import macho

MH_DYLIB = 6


def _command(order, command, payload):
    """构造一条 load command，并按 8 字节对齐。"""
    size = 8 + len(payload)
    padded = (size + 7) // 8 * 8
    return struct.pack(order + "II", command, padded) + payload + b"\0" * (
        padded - size)


def _dylib(order, name):
    """构造 dylib load command（name offset 固定为 24）。"""
    raw = name.encode("utf-8") + b"\0"
    return _command(order, macho.LC_LOAD_DYLIB, struct.pack(order + "I", 24) +
                    struct.pack(order + "III", 2, 0x10000, 0x10000) +
                    raw)


def _rpath(order, value):
    """构造 LC_RPATH（path offset 固定为 12）。"""
    return _command(order, macho.LC_RPATH, struct.pack(order + "I", 12) +
                    value.encode("utf-8") + b"\0")


def _thin(commands, cputype=0x01000007, filetype=macho.MH_EXECUTE,
          is_64=True):
    """构造一个 thin Mach-O。"""
    order = "<"
    magic = b"\xcf\xfa\xed\xfe" if is_64 else b"\xce\xfa\xed\xfe"
    body = b"".join(commands)
    header = magic + struct.pack(
        order + "IIIIIII", cputype, 3, filetype, len(commands), len(body),
        0, 0)
    if not is_64:
        header = magic + struct.pack(
            order + "IIIIII", cputype, 3, filetype, len(commands), len(body),
            0)
    return header + body


class TestMachO(unittest.TestCase):
    """解析 thin/fat、依赖、rpath 与损坏输入。"""

    def _write(self, data):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        path = Path(self._tmp.name) / "sample"
        path.write_bytes(data)
        path.chmod(0o755)
        return str(path)

    def test_thin_executable_dependencies_and_rpaths(self):
        data = _thin([
            _dylib("<", "@rpath/libfoo.dylib"),
                        _rpath("<", "@executable_path/../Frameworks"),
        ])
        path = self._write(data)
        self.assertTrue(macho.is_macho(path))
        self.assertTrue(macho.is_macho_executable(path))
        info = macho.macho_info(path)
        self.assertEqual(info.arch, "x86_64")
        self.assertEqual(info.filetype, macho.MH_EXECUTE)
        self.assertEqual(info.dependencies, ("@rpath/libfoo.dylib",))
        self.assertEqual(info.rpaths,
                         ("@executable_path/../Frameworks",))

    def test_dylib_is_not_reported_as_executable(self):
        path = self._write(_thin(
            [],
            filetype=MH_DYLIB))
        self.assertTrue(macho.is_macho(path))
        self.assertFalse(macho.is_macho_executable(path))

    def test_32_bit_and_big_endian_headers(self):
        data = _thin([], is_64=False)
        path = self._write(data)
        self.assertEqual(macho.macho_arch(path), "x86_64")
        # 大端 64 位：手工换字节序。
        order = ">"
        cmd = _command(order, macho.LC_LOAD_DYLIB,
                       struct.pack(order + "I", 24) +
                       struct.pack(order + "III", 2, 0, 0) +
                       b"@rpath/libfoo.dylib\0")
        data = (b"\xfe\xed\xfa\xcf" + struct.pack(
            order + "IIIIIII", 0x01000007, 3, macho.MH_EXECUTE, 1,
            len(cmd), 0, 0) + cmd)
        path = self._write(data)
        info = macho.macho_info(path)
        self.assertEqual(info.dependencies, ("@rpath/libfoo.dylib",))

    def test_fat_binary_selects_host_slice(self):
        thin = _thin([_dylib("<", "@rpath/libfoo.dylib")])
        # 一个 arm64 slice + 一个 x86_64 slice；固定宿主架构，保证在任意
        # 宿主（x86_64/aarch64）上断言的是同一个 slice。
        arm = _thin([], cputype=0x0100000C)
        x86 = thin
        data = build_fat_macho([(0x0100000C, arm), (0x01000007, x86)])
        path = self._write(data)
        with mock.patch("cxx_tools.pkg.deps.macho._host_arch",
                        return_value="x86_64"):
            info = macho.macho_info(path)
        self.assertEqual(info.arch, "x86_64")
        self.assertEqual(set(macho.macho_architectures(path)),
                         {"x86_64", "arm64"})
        self.assertEqual(info.dependencies, ("@rpath/libfoo.dylib",))

    def test_fat_binary_falls_back_when_host_arch_absent(self):
        """宿主架构不在 fat 里时取第一个已知架构的 slice。"""
        arm = _thin([_dylib("<", "@rpath/libarm.dylib")],
                    cputype=0x0100000C)
        data = build_fat_macho([(0x0100000C, arm)])
        path = self._write(data)
        with mock.patch("cxx_tools.pkg.deps.macho._host_arch",
                        return_value="x86_64"):
            info = macho.macho_info(path)
        self.assertEqual(info.arch, "arm64")
        self.assertEqual(info.dependencies, ("@rpath/libarm.dylib",))

    def test_fat64_cigam_is_recognized(self):
        """fat64 小端（CIGAM_64，文件头 BF BA FE CA）按 32 字节项解析。"""
        arm = _thin([], cputype=0x0100000C)
        x86 = _thin([_dylib("<", "@rpath/libfoo.dylib")])
        data = build_fat_macho([(0x0100000C, arm), (0x01000007, x86)],
                               is_64=True, big_endian=False)
        self.assertTrue(data.startswith(b"\xbf\xba\xfe\xca"))
        path = self._write(data)
        self.assertTrue(macho.is_macho(path))
        self.assertEqual(set(macho.macho_architectures(path)),
                         {"x86_64", "arm64"})
        with mock.patch("cxx_tools.pkg.deps.macho._host_arch",
                        return_value="x86_64"):
            info = macho.macho_info(path)
        self.assertEqual(info.arch, "x86_64")
        self.assertEqual(info.dependencies, ("@rpath/libfoo.dylib",))

    def test_fat64_big_endian_is_recognized(self):
        """fat64 大端（FAT_MAGIC_64）同样按 32 字节项解析。"""
        x86 = _thin([_dylib("<", "@rpath/libfoo.dylib")])
        data = build_fat_macho([(0x01000007, x86)], is_64=True,
                               big_endian=True)
        self.assertTrue(data.startswith(b"\xca\xfe\xba\xbf"))
        path = self._write(data)
        self.assertEqual(macho.macho_arch(path), "x86_64")
        self.assertEqual(macho.macho_info(path).dependencies,
                         ("@rpath/libfoo.dylib",))

    def test_fat_slice_outside_file_is_rejected(self):
        table = struct.pack(">II", 0xCAFEBABE, 1)
        table += struct.pack(">IIIII", 0x01000007, 0, 4096, 32, 0)
        path = self._write(table + b"\0" * 8)
        self.assertIsNone(macho.macho_info(path))

    def test_truncated_and_non_macho_are_safe(self):
        self.assertIsNone(macho.macho_info(self._write(b"\xcf\xfa\xed\xfe")))
        self.assertIsNone(macho.macho_info(self._write(b"not a binary")))
        self.assertFalse(macho.is_macho(self._write(b"MZ")))

    def test_unknown_cpu_arch(self):
        path = self._write(_thin([], cputype=0x12345678))
        self.assertEqual(macho.macho_arch(path), "unknown")

    def test_arm64_32_cputype_maps_to_arm64_32(self):
        """CPU_TYPE_ARM64_32(0x0200000C) 是 watchOS ILP32 架构，不是 arm64e。

        arm64e 是 ``CPU_TYPE_ARM64`` 的 cpusubtype，不是独立 cputype；把
        0x0200000C 映射成 arm64e 会让 arm64_32 产物的架构名/包名错误。
        """
        path = self._write(_thin([], cputype=0x0200000C))
        self.assertEqual(macho.macho_arch(path), "arm64_32")
        self.assertEqual(macho.macho_info(path).arch, "arm64_32")
        self.assertEqual(macho.macho_architectures(path), ("arm64_32",))

    def test_arm64_cputype_is_not_arm64e(self):
        """普通 arm64（0x0100000C）仍报告 arm64：arm64e 只差在 subtype。"""
        path = self._write(_thin([], cputype=0x0100000C))
        self.assertEqual(macho.macho_arch(path), "arm64")


if __name__ == "__main__":
    unittest.main()
