# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.deps.pe`` 的单元测试：PE 头、导入表与系统 DLL 判定。"""

import os
import shutil
import struct
import tempfile
import unittest
from unittest import mock


from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import write_bytes, write_text
from tests.support.pkg.pe import build_pe, write_pe

from cxx_tools.pkg import PackError
from cxx_tools.pkg.deps import pe


class TestPe(unittest.TestCase):
    """纯 Python 的 PE 解析；输入是构造的 PE 字节。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-pe-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _corrupt_directory_rva(self, path, directory_index):
        """把 PE 第 directory_index 个数据目录的 RVA 改成映射不到的地址。

        Args:
            path (str): PE 文件路径。
            directory_index (int): 数据目录序号；0 是导入表，13 是延迟导入。
        """
        with open(path, "rb") as stream:
            blob = bytearray(stream.read())
        pe_offset = struct.unpack_from("<I", blob, 0x3C)[0]
        offset = pe_offset + 24 + 112 + directory_index * 8
        struct.pack_into("<I", blob, offset, 0x900000)
        with open(path, "wb") as stream:
            stream.write(blob)

    def test_is_pe_detects_pe32_and_pe32_plus(self):
        """PE32 与 PE32+ 都被识别。"""
        path64 = write_pe(os.path.join(self.tmp, "app64.exe"),
                          ["KERNEL32.dll"])
        path32 = write_pe(os.path.join(self.tmp, "app32.exe"), [],
                          machine=0x14C, pe32_plus=False)
        self.assertTrue(pe.is_pe(path64))
        self.assertTrue(pe.is_pe(path32))

    def test_is_pe_non_pe_returns_false(self):
        """非 PE 文件返回 False。"""
        path = write_text(os.path.join(self.tmp, "script.sh"),
                          "#!/bin/sh\nexit 0\n")
        self.assertFalse(pe.is_pe(path))

    def test_machine_arch_maps_x64_and_x86(self):
        """Machine 字段映射为 win64/win32。"""
        path64 = write_pe(os.path.join(self.tmp, "app64.exe"), [])
        path32 = write_pe(os.path.join(self.tmp, "app32.exe"), [],
                          machine=0x14C, pe32_plus=False)
        self.assertEqual("win64", pe.machine_arch(path64))
        self.assertEqual("win32", pe.machine_arch(path32))

    def test_machine_arch_missing_file_returns_unknown(self):
        """文件不存在时返回 unknown。"""
        self.assertEqual("unknown",
                         pe.machine_arch(os.path.join(self.tmp, "absent.dll")))

    def test_read_imports_preserves_file_order(self):
        """导入表 DLL 名按文件里的顺序返回。"""
        path = write_pe(os.path.join(self.tmp, "app.exe"),
                        ["Qt6Core.dll", "libgcc_s_seh-1.dll",
                         "KERNEL32.dll"])
        self.assertEqual(["Qt6Core.dll", "libgcc_s_seh-1.dll",
                          "KERNEL32.dll"], pe.read_imports(path))

    def test_truncated_pe_raises_pack_error(self):
        """截断的 PE 文件收敛为 PackError。"""
        path = os.path.join(self.tmp, "broken.exe")
        dos = bytearray(0x40)
        dos[0:2] = b"MZ"
        struct.pack_into("<I", dos, 0x3C, 0x40)
        with open(path, "wb") as stream:
            stream.write(bytes(dos) + b"PE\0\0")
        with self.assertRaises(PackError):
            pe.read_imports(path)

    def test_unmappable_import_directory_returns_empty(self):
        """导入目录 RVA 映射不到文件数据时不静默当作"无依赖"。"""
        path = write_pe(os.path.join(self.tmp, "badimports.exe"),
                        ["KERNEL32.dll"])
        self._corrupt_directory_rva(path, 1)
        self.assertEqual([], pe.read_imports(path))

    def test_unmappable_import_name_keeps_other_names(self):
        """单个导入名解析失败时保留其余名字。"""
        path = write_pe(os.path.join(self.tmp, "badname.exe"),
                        ["GOOD.dll", "BAD.dll"])
        with open(path, "rb") as stream:
            blob = bytearray(stream.read())
        struct.pack_into("<I", blob, 0x400 + 20 + 12, 0x900000)
        with open(path, "wb") as stream:
            stream.write(blob)
        self.assertEqual(["GOOD.dll"], pe.read_imports(path))

    def test_is_system_dll_is_case_insensitive(self):
        """系统 DLL 判定大小写不敏感。"""
        for name in ("API-MS-WIN-CORE-FILE-L1-2-0.dll", "KERNEL32.dll",
                     "ucrtbase.dll", "VCRUNTIME140.dll", "AUTHZ.dll"):
            self.assertTrue(pe.is_system_dll(name), name)
        for name in ("Qt6Core.dll", "libgcc_s_seh-1.dll",
                     "libstdc++-6.dll"):
            self.assertFalse(pe.is_system_dll(name), name)

    def test_is_system_dll_detects_file_in_system_root(self):
        """白名单外的 DLL 在 System32 下存在即视为系统 DLL。"""
        root = os.path.join(self.tmp, "winroot")
        system32 = os.path.join(root, "System32")
        os.makedirs(system32)
        write_text(os.path.join(system32, "customsystem.dll"), "")
        old_root = os.environ.get("SystemRoot")
        self.addCleanup(self._restore_system_root, old_root)
        os.environ["SystemRoot"] = root
        with fake_host(True):
            self.assertTrue(pe.is_system_dll("CUSTOMSYSTEM.dll"))
            self.assertFalse(pe.is_system_dll("Qt6Core.dll"))

    def test_system_root_autodetected_only_on_windows(self):
        """未注入 system_root 时只在 Windows 上读取 SystemRoot。"""
        root = os.path.join(self.tmp, "winroot2")
        system32 = os.path.join(root, "System32")
        os.makedirs(system32)
        write_text(os.path.join(system32, "anothersystem.dll"), "")
        old_root = os.environ.get("SystemRoot")
        self.addCleanup(self._restore_system_root, old_root)
        os.environ["SystemRoot"] = root
        with fake_host(True):
            self.assertTrue(pe.is_system_dll("anothersystem.dll"))
        with fake_host(False):
            self.assertFalse(pe.is_system_dll("anothersystem.dll"))

    @staticmethod
    def _restore_system_root(old_root):
        """恢复 SystemRoot 环境变量。"""
        if old_root is None:
            os.environ.pop("SystemRoot", None)
        else:
            os.environ["SystemRoot"] = old_root

    def test_import_basename_strips_path(self):
        """导入名的路径部分被去掉。"""
        self.assertEqual("Qt6Core.dll",
                         pe.import_basename("C:\\Qt\\Qt6Core.dll"))
        self.assertEqual("libfoo.dll",
                         pe.import_basename("bin/libfoo.dll"))


    def test_machine_arch_non_pe_returns_unknown(self):
        """非 PE 文件探测架构返回 unknown。"""
        path = write_text(os.path.join(self.tmp, "plain.txt"), "text\n")
        self.assertEqual("unknown", pe.machine_arch(path))

    def test_machine_arch_truncated_coff_returns_unknown(self):
        """COFF 头不足 2 字节时返回 unknown。"""
        path = write_bytes(os.path.join(self.tmp, "trunc.exe"),
                           build_pe([], truncate_after=0x45))
        self.assertEqual("unknown", pe.machine_arch(path))

    def test_read_imports_includes_delay_imports(self):
        """delay-load 导入表里的 DLL 也返回（运行时同样需要随包提供）。"""
        path = write_pe(os.path.join(self.tmp, "delay.exe"),
                        ["KERNEL32.dll"],
                        delay_imports=["delayed.dll", "libgcc_s_seh-1.dll"])
        self.assertEqual(
            ["KERNEL32.dll", "delayed.dll", "libgcc_s_seh-1.dll"],
            pe.read_imports(path))

    def test_read_imports_dedupes_delay_and_regular(self):
        """同一 DLL 同时出现在普通导入与延迟导入时只返回一次。"""
        path = write_pe(os.path.join(self.tmp, "dupdelay.exe"),
                        ["Qt6Core.dll", "KERNEL32.dll"],
                        delay_imports=["qt6core.dll"])
        self.assertEqual(["Qt6Core.dll", "KERNEL32.dll"],
                         pe.read_imports(path))

    def test_read_imports_unmappable_delay_directory_keeps_regular(self):
        """延迟导入目录 RVA 映射不到数据时保留普通导入结果。"""
        path = write_pe(os.path.join(self.tmp, "baddelay.exe"),
                        ["KERNEL32.dll"], delay_imports=["delayed.dll"])
        self._corrupt_directory_rva(path, 13)
        self.assertEqual(["KERNEL32.dll"], pe.read_imports(path))

    def test_read_imports_truncated_delay_name_skipped(self):
        """延迟导入名被截断（无结尾 NUL）时不返回半截名字。"""
        blob = build_pe(["KERNEL32.dll"], delay_imports=["delayed.dll"])
        marker = b"delayed.dll"
        cut = blob.rfind(marker) + len(marker)   # 去掉名字末尾的 NUL
        path = os.path.join(self.tmp, "truncdelay.exe")
        with open(path, "wb") as stream:
            stream.write(blob[:cut])
        self.assertEqual(["KERNEL32.dll"], pe.read_imports(path))

    def test_read_imports_non_pe_returns_empty(self):
        """非 PE 文件没有导入表，返回空列表。"""
        path = write_text(os.path.join(self.tmp, "script.sh"),
                          "#!/bin/sh\nexit 0\n")
        self.assertEqual([], pe.read_imports(path))

    def test_read_imports_unknown_optional_magic_returns_empty(self):
        """OptionalHeader magic 未知时告警并返回已解析结果（空）。"""
        path = write_bytes(os.path.join(self.tmp, "badmagic.exe"),
                           build_pe(["KERNEL32.dll"], optional_magic=0x999))
        self.assertEqual([], pe.read_imports(path))

    def test_read_imports_truncated_optional_header_returns_empty(self):
        """COFF 声明的 OptionalHeader 小于数据目录需求时返回空。"""
        path = write_bytes(os.path.join(self.tmp, "shortopt.exe"),
                           build_pe(["KERNEL32.dll"], optional_size=2))
        self.assertEqual([], pe.read_imports(path))

    def test_read_imports_zero_import_directory_returns_empty(self):
        """导入目录 RVA 为 0 表示没有导入表，返回空列表。"""
        path = write_bytes(os.path.join(self.tmp, "noimport.exe"),
                           build_pe(["KERNEL32.dll"], import_rva=0))
        self.assertEqual([], pe.read_imports(path))

    def test_read_imports_delay_only_pe_keeps_delay_imports(self):
        """没有普通导入目录时仍要读出 delay-load 导入（否则依赖静默漏收）。"""
        path = write_bytes(
            os.path.join(self.tmp, "delayonly.exe"),
            build_pe([], import_rva=0, delay_imports=["delayed.dll"]))
        self.assertEqual(["delayed.dll"], pe.read_imports(path))

    def test_is_system_dll_empty_name_returns_false(self):
        """空名字不是系统 DLL。"""
        self.assertFalse(pe.is_system_dll(""))
        self.assertFalse(pe.is_system_dll("   "))

    @staticmethod
    def _patch_import_size(blob, size):
        """改写导入目录的 SizeOfImportDirectory 字段。"""
        data = bytearray(blob)
        pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
        size_offset = pe_offset + 24 + 112 + 8 + 4
        struct.pack_into("<I", data, size_offset, size)
        return bytes(data)

    def _write_blob(self, name, blob):
        """写入构造的字节并返回路径。"""
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as stream:
            stream.write(blob)
        return path

    def test_small_import_size_does_not_truncate_imports(self):
        """SizeOfImportDirectory 偏小时仍读完全部描述符并告警，不静默漏收。"""
        blob = self._patch_import_size(
            build_pe(["liba.dll", "libb.dll", "libc.dll"]), 20)
        path = self._write_blob("smallsize.exe", blob)
        with mock.patch.object(pe, "warn") as warned:
            names = pe.read_imports(path)
        self.assertEqual(["liba.dll", "libb.dll", "libc.dll"], names)
        messages = [str(call.args[0]) for call in warned.call_args_list]
        self.assertTrue(any("Size" in item for item in messages), messages)

    def test_honest_import_size_produces_no_warning(self):
        """正常 PE 的 Size 与实际描述符表一致时不告警。"""
        path = write_pe(os.path.join(self.tmp, "normal.exe"),
                        ["KERNEL32.dll", "libgcc_s_seh-1.dll"])
        with mock.patch.object(pe, "warn") as warned:
            names = pe.read_imports(path)
        self.assertEqual(["KERNEL32.dll", "libgcc_s_seh-1.dll"], names)
        warned.assert_not_called()

    def test_unterminated_import_table_warns(self):
        """导入表在节内没有全零终止描述符时告警而不是静默结束。"""
        blob = bytearray(build_pe([]))
        pe_offset = struct.unpack_from("<I", blob, 0x3C)[0]
        section_header = pe_offset + 24 + 240
        raw_size, raw_pointer = struct.unpack_from(
            "<II", blob, section_header + 16)
        blob[raw_pointer:raw_pointer + raw_size] = b"\xff" * raw_size
        path = self._write_blob("unterminated.exe", bytes(blob))
        with mock.patch.object(pe, "warn") as warned:
            self.assertEqual([], pe.read_imports(path))
        messages = [str(call.args[0]) for call in warned.call_args_list]
        self.assertTrue(any("null terminator" in item for item in messages),
                        messages)


if __name__ == "__main__":
    unittest.main()
