# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.deps.elf`` 的单元测试：ELF 识别与 readelf/ldd 输出解析。"""

import os
import shutil
import tempfile
import unittest


from tests.support.pkg.elf import (build_elf32, build_elf64_big_endian,
                               build_elf64_truncated_header,
                               build_elf_extended_section_count,
                               build_elf_huge_section_count,
                               build_elf_program, build_elf_with_program_headers,
                               build_elf_with_section_table, build_pie,
                               build_shared_library, build_static_pie,
                               write_elf, write_elf_bytes)
from tests.support.pkg.fs import write_bytes
from tests.support.pkg.platform import posix_only
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fs import write_text

from cxx_tools.pkg.deps import elf


class TestElf(unittest.TestCase):
    """解析类函数：输入是构造文件或替身返回的 readelf/ldd 文本。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-elf-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp, tools=())

    def test_is_elf_magic_returns_true(self):
        """ELF 魔数文件被识别。"""
        self.assertTrue(elf.is_elf(write_elf(os.path.join(self.tmp, "app"))))

    def test_is_elf_non_elf_returns_false(self):
        """普通文本文件不是 ELF。"""
        path = write_text(os.path.join(self.tmp, "readme.txt"), "text\n")
        self.assertFalse(elf.is_elf(path))

    def test_is_elf_missing_file_returns_false(self):
        """文件不存在时返回 False，而不是抛异常。"""
        self.assertFalse(elf.is_elf(os.path.join(self.tmp, "absent")))

    def test_has_dynamic_section_detects_dynamic_elf(self):
        """带 SHT_DYNAMIC 段表项的 ELF 判定为动态链接。"""
        path = write_elf(os.path.join(self.tmp, "dynamic"))
        self.assertTrue(elf.has_dynamic_section(path))

    def test_has_dynamic_section_static_elf_returns_false(self):
        """静态 ELF 没有动态段。"""
        path = write_elf(os.path.join(self.tmp, "static"), dynamic=False)
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_short_file_returns_false(self):
        """截断文件返回 False，不抛异常。"""
        path = write_text(os.path.join(self.tmp, "short"), "\x7fELF")
        self.assertFalse(elf.has_dynamic_section(path))

    def test_read_needed_parses_needed_entries(self):
        """readelf -d 输出中的 NEEDED 条目按顺序返回。"""
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: [libfoo.so.1]\n"
            " 0x0000000000000001 (NEEDED)  Shared library: [libbar.so.2]\n")
        self.assertEqual(["libfoo.so.1", "libbar.so.2"],
                         elf.read_needed("app", "readelf", commands=self.chain.runner))

    def test_ldd_map_parses_soname_paths(self):
        """ldd 输出被解析为 soname → 宿主路径映射。"""
        self.chain.runner.ldd_output = (
            "\tlibfoo.so.1 => /usr/lib/libfoo.so.1 (0x00007f00)\n")
        self.assertEqual({"libfoo.so.1": "/usr/lib/libfoo.so.1"},
                         elf.ldd_map("app", commands=self.chain.runner)[0])

    def test_ldd_map_returns_empty_for_static_executable(self):
        """非动态可执行文件返回空映射。"""
        self.chain.runner.ldd_output = "not a dynamic executable\n"
        self.assertEqual(({}, set()),
                         elf.ldd_map("app", commands=self.chain.runner))

    def test_ldd_map_reports_missing_dependencies(self):
        """ldd 报告 not found 的 soname 收进 missing 集合，不直接抛错。"""
        self.chain.runner.ldd_output = (
            "\tlibmissing.so => not found\n"
            "\tlibfoo.so.1 => /usr/lib/libfoo.so.1 (0x00007f00)\n")
        mapping, missing = elf.ldd_map("app", commands=self.chain.runner)
        self.assertEqual({"libfoo.so.1": "/usr/lib/libfoo.so.1"}, mapping)
        self.assertEqual({"libmissing.so"}, missing)

    def test_machine_arch_maps_aarch64(self):
        """readelf Machine 字段映射为三套架构名。"""
        self.chain.runner.machine = "AArch64"
        self.assertEqual(("aarch64", "arm64", "aarch64"),
                         elf.machine_arch("app", commands=self.chain.runner))

    def test_machine_arch_unknown_machine_returns_unknown(self):
        """未识别 Machine 返回 unknown 三连。"""
        self.chain.runner.machine = "Some Future CPU"
        self.assertEqual(("unknown", "unknown", "unknown"),
                         elf.machine_arch("app", commands=self.chain.runner))


    def test_has_dynamic_section_truncated_elf64_header_returns_false(self):
        """声明为 64 位但文件不足 64 字节时返回 False。"""
        path = write_bytes(os.path.join(self.tmp, "trunc64"),
                           build_elf64_truncated_header())
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_elf32_dynamic_returns_true(self):
        """ELF32 按 32 位段表字段解析出动态段。"""
        path = write_bytes(os.path.join(self.tmp, "elf32"),
                           build_elf32(dynamic=True))
        self.assertTrue(elf.has_dynamic_section(path))

    def test_has_dynamic_section_elf32_static_returns_false(self):
        """ELF32 静态文件没有动态段。"""
        path = write_bytes(os.path.join(self.tmp, "elf32static"),
                           build_elf32(dynamic=False))
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_elf32_big_endian_returns_true(self):
        """ELF32 大端的动态段字段按大端解析。"""
        path = write_bytes(
            os.path.join(self.tmp, "elf32be"),
            build_elf32(dynamic=True, big_endian=True))
        self.assertTrue(elf.has_dynamic_section(path))

    def test_has_dynamic_section_elf32_big_endian_static_returns_false(self):
        """ELF32 大端静态文件没有动态段。"""
        path = write_bytes(
            os.path.join(self.tmp, "elf32bstatic"),
            build_elf32(dynamic=False, big_endian=True))
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_elf64_big_endian_returns_true(self):
        """ELF64 大端的动态段字段按大端解析。"""
        path = write_bytes(
            os.path.join(self.tmp, "elf64be"),
            build_elf64_big_endian(dynamic=True))
        self.assertTrue(elf.has_dynamic_section(path))

    def test_has_dynamic_section_elf64_big_endian_static_returns_false(self):
        """ELF64 大端静态文件没有动态段。"""
        path = write_bytes(
            os.path.join(self.tmp, "elf64bstatic"),
            build_elf64_big_endian(dynamic=False))
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_extended_section_count_dynamic(self):
        """e_shnum = 0 的扩展节索引：真实节数从 0 号节头 sh_size 读取。"""
        path = write_bytes(
            os.path.join(self.tmp, "elfext"),
            build_elf_extended_section_count(dynamic=True))
        self.assertTrue(elf.has_dynamic_section(path))

    def test_has_dynamic_section_extended_section_count_static(self):
        """扩展节索引下没有 SHT_DYNAMIC 时返回 False。"""
        path = write_bytes(
            os.path.join(self.tmp, "elfextstatic"),
            build_elf_extended_section_count(dynamic=False))
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_program_header_dynamic(self):
        """没有节表但有 PT_DYNAMIC 程序头的 ELF 判定为动态链接。"""
        path = write_bytes(
            os.path.join(self.tmp, "elfphdr"),
            build_elf_with_program_headers(dynamic=True))
        self.assertTrue(elf.has_dynamic_section(path))

    def test_has_dynamic_section_program_header_load_only_returns_false(self):
        """只有 PT_LOAD 程序头（静态链接）返回 False。"""
        path = write_bytes(
            os.path.join(self.tmp, "elfphdrstatic"),
            build_elf_with_program_headers(dynamic=False))
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_huge_section_count_returns_false(self):
        """巨大的 e_shentsize/e_shnum 不会按声明值分配内存，直接返回 False。"""
        path = write_bytes(
            os.path.join(self.tmp, "elfhuge"),
            build_elf_huge_section_count())
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_without_section_table_returns_false(self):
        """段表偏移/项大小/项数任一为 0 时直接返回 False。"""
        for shoff, shentsize, shnum in ((0, 64, 1), (64, 0, 1), (64, 64, 0)):
            path = write_bytes(
                os.path.join(self.tmp, "nosection"),
                build_elf_with_section_table(shoff=shoff, shentsize=shentsize,
                                             shnum=shnum))
            self.assertFalse(elf.has_dynamic_section(path),
                             (shoff, shentsize, shnum))

    def test_has_dynamic_section_short_entry_is_skipped(self):
        """段表项不足 8 字节时跳过，最终判定为无动态段。"""
        path = write_bytes(
            os.path.join(self.tmp, "shortentry"),
            build_elf_with_section_table(shoff=64, shentsize=4, shnum=1,
                                         entry=b"\0" * 4))
        self.assertFalse(elf.has_dynamic_section(path))

    def test_has_dynamic_section_unreadable_path_returns_false(self):
        """目录路径打不开时返回 False 而不是抛异常。"""
        self.assertFalse(elf.has_dynamic_section(self.tmp))

    def test_read_needed_ignores_non_needed_and_malformed_lines(self):
        """非 NEEDED 行与缺方括号的行被忽略，只保留合法条目。"""
        self.chain.runner.needed_output = (
            " 0x000000000000001d (RUNPATH)  Library runpath: [/opt/lib]\n"
            " 0x0000000000000001 (NEEDED)  Shared library: libbroken.so\n"
            " 0x0000000000000001 (NEEDED)  Shared library: [libok.so.1]\n")
        self.assertEqual(["libok.so.1"], elf.read_needed("app", "readelf", commands=self.chain.runner))

    def test_ldd_map_keeps_path_with_parentheses(self):
        """ldd 路径本身含 " (b)" 时不被地址后缀解析截断。"""
        self.chain.runner.ldd_output = (
            "\tlibfoo.so.1 => /tmp/a (b)/libfoo.so.1 (0x00007f00)\n")
        self.assertEqual(
            {"libfoo.so.1": "/tmp/a (b)/libfoo.so.1"},
            elf.ldd_map("app", commands=self.chain.runner)[0])

    def test_ldd_map_keeps_absolute_path_with_parentheses(self):
        """无 soname 的绝对路径行同样保留路径里的括号。"""
        self.chain.runner.ldd_output = (
            "/opt/lib (x86)/libfoo.so.1 (0x00007f00)\n")
        self.assertEqual(
            {"libfoo.so.1": "/opt/lib (x86)/libfoo.so.1"},
            elf.ldd_map("app", commands=self.chain.runner)[0])

    def test_ldd_map_not_found_with_extra_spaces(self):
        """not found 行带多余空白仍识别为 missing。"""
        self.chain.runner.ldd_output = (
            "\tlibmissing.so  =>\tnot found\n")
        self.assertEqual(({}, {"libmissing.so"}),
                         elf.ldd_map("app", commands=self.chain.runner))

    def test_ldd_map_accepts_absolute_and_unresolved_lines(self):
        """无 soname 的绝对路径行记入映射，右侧无法解析的条目被忽略。"""
        self.chain.runner.ldd_output = (
            "\tlinux-vdso.so.1 (0x00007ffe)\n"
            "\tlibbar.so =>\n"
            "/lib64/ld-linux-x86-64.so.2 (0x00007f01)\n")
        self.assertEqual(
            {"ld-linux-x86-64.so.2": "/lib64/ld-linux-x86-64.so.2"},
            elf.ldd_map("app", commands=self.chain.runner)[0])

    def test_machine_arch_skips_lines_before_machine(self):
        """Machine 之前的无关行被跳过，仍能映射架构。"""
        self.chain.runner.expect(
            lambda call: "-h" in call.command,
            output="ELF Header:\n  Type: EXEC\n  Machine: AArch64\n")
        self.assertEqual(("aarch64", "arm64", "aarch64"),
                         elf.machine_arch("app", commands=self.chain.runner))

    def test_machine_arch_without_machine_line_returns_unknown(self):
        """输出里没有 Machine 行时返回 unknown 三连。"""
        self.chain.runner.expect(
            lambda call: "-h" in call.command,
            output="ELF Header:\n  Type: EXEC\n")
        self.assertEqual(("unknown", "unknown", "unknown"),
                         elf.machine_arch("app", commands=self.chain.runner))


class TestIsElfExecutable(unittest.TestCase):
    """可执行 ELF 判定：ET_EXEC / PIE(PT_INTERP) / 共享库 / 权限位。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-elf-exec-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _write(self, name, data):
        """写入字节并补可执行位（权限分支由用例自己改）。"""
        path = write_bytes(os.path.join(self.tmp, name), data)
        os.chmod(path, 0o755)
        return path

    @staticmethod
    def _et_dyn(interp):
        """构造 ET_DYN，可选地把第一个程序头改成 PT_INTERP。"""
        data = bytearray(build_elf_with_program_headers(dynamic=True))
        data[16:18] = (3).to_bytes(2, "little")      # e_type = ET_DYN
        data[64:68] = (3 if interp else 1).to_bytes(4, "little")
        return bytes(data)

    @staticmethod
    def _static_pie(entry=0x401000):
        """构造静态 PIE 形态：ET_DYN + PT_LOAD + 非零 e_entry、无解释器。"""
        data = bytearray(build_elf_with_program_headers(dynamic=False))
        data[16:18] = (3).to_bytes(2, "little")      # e_type = ET_DYN
        data[24:32] = entry.to_bytes(8, "little")    # e_entry
        return bytes(data)

    def test_static_pie_with_entry_and_load_is_executable(self):
        """ET_DYN + 无 PT_INTERP + 非零入口 + PT_LOAD（static-pie）可执行。"""
        self.assertTrue(elf.is_elf_executable(
            self._write("staticpie", self._static_pie())))

    def test_et_dyn_without_load_is_not_executable(self):
        """ET_DYN 有入口地址但没有 PT_LOAD 时仍不是可执行程序。"""
        data = bytearray(self._static_pie())
        data[64:68] = (2).to_bytes(4, "little")      # PT_DYNAMIC
        self.assertFalse(elf.is_elf_executable(
            self._write("weird", bytes(data))))

    def test_et_dyn_with_zero_entry_is_not_executable(self):
        """e_entry 为 0 的 ET_DYN 即便有 PT_LOAD 也按共享库处理。"""
        self.assertFalse(elf.is_elf_executable(
            self._write("zeroentry", self._static_pie(entry=0))))

    def test_et_exec_is_executable(self):
        """ET_EXEC 是可执行程序。"""
        self.assertTrue(elf.is_elf_executable(
            write_elf(os.path.join(self.tmp, "app"))))

    def test_pie_with_interp_is_executable(self):
        """ET_DYN + PT_INTERP（PIE）是可执行程序。"""
        self.assertTrue(elf.is_elf_executable(
            self._write("pie", self._et_dyn(interp=True))))

    def test_shared_library_without_interp_is_not_executable(self):
        """ET_DYN 没有 PT_INTERP 是共享库，不能当主程序。"""
        self.assertFalse(elf.is_elf_executable(
            self._write("libapp.so", self._et_dyn(interp=False))))

    @posix_only("Windows 没有 POSIX 可执行位语义")
    def test_et_exec_without_exec_bit_is_not_executable(self):
        """POSIX 上 ET_EXEC 但没有可执行位不是可执行程序（否则打出的包无法启动）。"""
        path = write_elf(os.path.join(self.tmp, "app"))
        os.chmod(path, 0o644)
        self.assertFalse(elf.is_elf_executable(path))

    def test_non_elf_returns_false(self):
        """非 ELF 文件返回 False。"""
        path = write_text(os.path.join(self.tmp, "script.sh"), "#!/bin/sh\n")
        os.chmod(path, 0o755)
        self.assertFalse(elf.is_elf_executable(path))

    def test_missing_file_returns_false(self):
        """文件不存在时返回 False 而不是抛异常。"""
        self.assertFalse(elf.is_elf_executable(
            os.path.join(self.tmp, "absent")))


class TestIsStaticPie(unittest.TestCase):
    """P-K2：静态 PIE 的识别（无动态加载器，不能被 patchelf 改写）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-elf-pie-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _write(self, name, data):
        return write_elf_bytes(os.path.join(self.tmp, name), data)

    def test_static_pie_is_detected(self):
        """ET_DYN + 无 PT_INTERP + 非零入口 + PT_LOAD 判为静态 PIE。"""
        path = self._write("static-pie", build_static_pie())
        self.assertTrue(elf.is_static_pie(path))

    def test_regular_pie_is_not_static_pie(self):
        """带 PT_INTERP 的普通 PIE 不是静态 PIE。"""
        path = self._write("pie", build_pie())
        self.assertFalse(elf.is_static_pie(path))

    def test_shared_library_is_not_static_pie(self):
        """共享库虽然无解释器，但入口为 0，不是静态 PIE。"""
        path = self._write("lib.so", build_shared_library())
        self.assertFalse(elf.is_static_pie(path))

    def test_static_executable_is_not_static_pie(self):
        """ET_EXEC 静态可执行文件（无动态段）不是静态 PIE。"""
        path = self._write("static", build_elf_program(
            (1,), e_type=2, entry=0x401000))
        self.assertFalse(elf.is_static_pie(path))

    def test_truncated_or_missing_file_is_not_static_pie(self):
        """截断/不存在的文件按 False 处理，不抛异常。"""
        path = self._write("truncated", build_static_pie()[:40])
        self.assertFalse(elf.is_static_pie(path))
        self.assertFalse(elf.is_static_pie(
            os.path.join(self.tmp, "absent")))


if __name__ == "__main__":
    unittest.main()
