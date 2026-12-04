# -*- coding: utf-8 -*-
"""Mach-O 解析器的单元测试（用合成头，不依赖 macOS 工具链）。"""

import struct
import tempfile
import unittest
from pathlib import Path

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
        # 一个 arm64 slice + 一个 x86_64 slice；host 在 CI 上通常是 x86_64。
        arm = _thin([], cputype=0x0100000C)
        x86 = thin
        count = 2
        table_size = 8 + count * 20
        arm_offset = table_size
        x86_offset = table_size + len(arm)
        table = struct.pack(">II", 0xCAFEBABE, count)
        table += struct.pack(">IIIII", 0x0100000C, 0, arm_offset,
                             len(arm), 0)
        table += struct.pack(">IIIII", 0x01000007, 0, x86_offset,
                             len(x86), 0)
        path = self._write(table + arm + x86)
        info = macho.macho_info(path)
        self.assertIn(info.arch, ("x86_64", "arm64"))
        self.assertEqual(set(macho.macho_architectures(path)),
                         {"x86_64", "arm64"})
        self.assertEqual(info.dependencies, ("@rpath/libfoo.dylib",))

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


if __name__ == "__main__":
    unittest.main()
