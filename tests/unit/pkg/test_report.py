# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.report`` 的单元测试：manifest、GLIBC 审计与校验和。"""

import hashlib
import io
import os
import shutil
import stat
import tempfile
import unittest
import contextlib


from tests.support.pkg.elf import write_elf
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fs import ensure_parent, write_bytes, write_text
from tests.support.pkg.platform import posix_only, requires_symlinks

from cxx_tools.pkg import Config, PackError
from cxx_tools.pkg import report


class TestReport(unittest.TestCase):
    """结果报告的公开函数：纯计算或只读输出。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-report-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)

    def _config(self, text=""):
        """写一份配置并加载。"""
        path = write_text(os.path.join(self.tmp, "cxx_pkg.toml"),
                          '[project]\nname= "demo"\n' + text)
        return Config(path)

    def _stage(self):
        """创建 staging 目录并返回路径。"""
        stage = os.path.join(self.tmp, "stage")
        if not os.path.isdir(stage):
            os.makedirs(stage)
        return stage

    def _stage_with_elf(self, *names):
        """在 staging 下写指定名字的最小 ELF，返回 staging 目录。

        Args:
            *names (str): staging 下的可执行文件名。

        Returns:
            str: staging 目录。
        """
        stage = self._stage()
        for name in names:
            write_elf(os.path.join(stage, name))
        return stage

    def _hide_readelf(self):
        """把 PATH 收窄到假 bin 并移除 readelf，模拟工具缺失。"""
        old_path = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir
        self.chain.bin.remove("readelf")

    def test_human_size_formats_bytes(self):
        """小于 1K 的值按字节显示。"""
        self.assertEqual("512B", report.human_size(512))

    def test_human_size_formats_kilobytes(self):
        """1K 以上按保留一位小数显示。"""
        self.assertEqual("1.5K", report.human_size(1536))

    def test_human_size_formats_megabytes(self):
        """1M 以上同样保留一位小数。"""
        self.assertEqual("2.0M", report.human_size(2 * 1024 * 1024))

    def test_print_manifest_lists_stage_without_error(self):
        """manifest 打印 staging 内容并正常返回（输出格式不是断言重点）。"""
        stage = self._stage()
        ensure_parent(os.path.join(stage, "app"))
        write_text(os.path.join(stage, "app"), "x")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIsNone(report.print_manifest(stage))
        self.assertNotEqual("", output.getvalue())

    def test_glibc_requirement_returns_none_without_metadata(self):
        """没有 GLIBC 版本需求时返回 (None, 0)。"""
        stage = self._stage_with_elf("app")
        self.assertEqual((None, 0),
                         report.glibc_requirement(stage, "readelf", commands=self.chain.runner))

    def test_glibc_requirement_skips_static_elf_without_readelf(self):
        """静态 ELF 没有动态段，不调用 readelf，缺 readelf 也不失败。"""
        stage = self._stage()
        write_elf(os.path.join(stage, "app"), dynamic=False)
        self._hide_readelf()
        self.assertEqual((None, 0),
                         report.glibc_requirement(stage, "readelf", commands=self.chain.runner))
        self.assertEqual([], self.chain.runner.calls)

    def test_glibc_requirement_missing_readelf_dynamic_raises(self):
        """有动态 ELF 但缺 readelf 时不能伪装成“没有 GLIBC 需求”。"""
        stage = self._stage_with_elf("app")
        self._hide_readelf()
        with self.assertRaises(PackError):
            report.glibc_requirement(stage, "readelf", commands=self.chain.runner)

    def test_glibc_requirement_readelf_failure_raises(self):
        """readelf 执行失败时不能把空输出当成“没有 GLIBC 需求”。"""
        stage = self._stage_with_elf("app")
        self.chain.runner.expect(
            lambda call: "--version-info" in call.command,
            output="", returncode=1)
        with self.assertRaises(PackError):
            report.glibc_requirement(stage, "readelf", commands=self.chain.runner)

    def test_glibc_requirement_returns_max_and_file_count(self):
        """返回最高的 GLIBC 需求与参与统计的文件数。"""
        stage = self._stage_with_elf("a", "b")
        self.chain.runner.version_info_output = (
            "Name: GLIBC_2.17\nName: GLIBC_2.28\n")
        required, count = report.glibc_requirement(stage, "readelf", commands=self.chain.runner)
        self.assertEqual((2, 28), required)
        self.assertEqual(2, count)

    def test_check_glibc_fails_when_limit_exceeded(self):
        """需求超过 max_glibc 时阻止写包。"""
        stage = self._stage_with_elf("app")
        self.chain.runner.version_info_output = "Name: GLIBC_2.34\n"
        config = self._config('[package]\nmax_glibc= "2.28"\n')
        with self.assertRaises(PackError):
            report.check_glibc(config, stage, commands=self.chain.runner)

    def test_check_glibc_passes_when_limit_satisfied(self):
        """需求不超过 max_glibc 时正常返回。"""
        stage = self._stage_with_elf("app")
        self.chain.runner.version_info_output = "Name: GLIBC_2.17\n"
        config = self._config('[package]\nmax_glibc= "2.28"\n')
        report.check_glibc(config, stage, commands=self.chain.runner)

    def test_check_glibc_reports_only_when_not_enforced(self):
        """enforce = False 时只报告，不因超限失败。"""
        stage = self._stage_with_elf("app")
        self.chain.runner.version_info_output = "Name: GLIBC_2.34\n"
        config = self._config('[package]\nmax_glibc= "2.28"\n')
        report.check_glibc(config, stage, enforce=False, commands=self.chain.runner)

    def test_check_glibc_unavailable_with_limit_raises(self):
        """设置了 max_glibc 但无法审计时不能静默放行。"""
        stage = self._stage_with_elf("app")
        self._hide_readelf()
        config = self._config('[package]\nmax_glibc= "2.28"\n')
        with self.assertRaises(PackError):
            report.check_glibc(config, stage, commands=self.chain.runner)

    def test_write_checksums_writes_sha256sums(self):
        """默认生成 SHA256SUMS，内容含真实摘要与包名。"""
        out_dir = os.path.join(self.tmp, "dist")
        os.makedirs(out_dir)
        created = [write_text(os.path.join(out_dir, "demo-1.0.0.tar.gz"),
                              "package-bytes")]
        path = report.write_checksums(self._config(""), out_dir, created)
        with open(path, "rb") as stream:
            data = stream.read()
        text = data.decode("utf-8")
        digest = hashlib.sha256(b"package-bytes").hexdigest()
        self.assertIn(digest, text)
        self.assertIn("demo-1.0.0.tar.gz", text)
        # 跨平台文本产物：无论宿主平台都用 LF，`sha256sum -c` 才能跨平台校验。
        self.assertNotIn(b"\r", data)
        self.assertTrue(data.endswith(b"\n"))

    @posix_only("POSIX 权限位")
    def test_write_checksums_uses_umask_default_permissions(self):
        """R3P-5：SHA256SUMS 是公共校验文件，权限与其它包产物一致。"""
        out_dir = os.path.join(self.tmp, "dist")
        os.makedirs(out_dir)
        created = [write_text(os.path.join(out_dir, "demo-1.0.0.tar.gz"),
                              "package-bytes")]
        path = report.write_checksums(self._config(""), out_dir, created)
        mask = os.umask(0)
        os.umask(mask)
        expected = 0o666 & ~mask
        mode = stat.S_IMODE(os.stat(path).st_mode)
        self.assertEqual(expected, mode)
        # 不能继承 mkstemp 的 0600：同组/其它账号（发布脚本、容器 COPY 后
        # 切换用户）要能读校验文件。
        if not mask & 0o077:
            self.assertTrue(mode & 0o044,
                            "SHA256SUMS is not group/other readable: %o"
                            % mode)

    def test_glibc_audit_uses_c_locale(self):
        """GLIBC 审计的 readelf 调用用 C locale 固定输出。"""
        stage = self._stage_with_elf("app")
        self.chain.runner.version_info_output = "Name: GLIBC_2.34\n"
        report.glibc_requirement(stage, "readelf", commands=self.chain.runner)
        calls = [call for call in self.chain.calls()
                 if "--version-info" in call.command]
        self.assertTrue(calls)
        self.assertEqual("C", calls[0].env.get("LC_ALL"))
        self.assertEqual("C", calls[0].env.get("LANG"))

    def test_write_checksums_disabled_returns_none(self):
        """checksums = false 时不生成校验和文件。"""
        out_dir = os.path.join(self.tmp, "dist")
        os.makedirs(out_dir)
        created = [write_text(os.path.join(out_dir, "pkg.tar.gz"), "x")]
        config = self._config('[package]\nchecksums= false\n')
        self.assertIsNone(report.write_checksums(config, out_dir, created))
        self.assertFalse(os.path.isfile(os.path.join(out_dir,
                                                     "SHA256SUMS")))

    def test_write_checksums_without_packages_returns_none(self):
        """没有产物时不创建空校验和文件。"""
        out_dir = os.path.join(self.tmp, "dist")
        os.makedirs(out_dir)
        self.assertIsNone(report.write_checksums(self._config(""), out_dir,
                                                 []))

    def test_write_checksums_disabled_removes_stale_manifest(self):
        """checksums = false 时删除上一次运行留下、确认由本工具生成的清单。

        否则旧清单会继续指向旧包（甚至已删除的包），自动化脚本会把
        ``sha256sum -c`` 的结论当成当前产物的。
        """
        out_dir = os.path.join(self.tmp, "dist")
        os.makedirs(out_dir)
        # 工具只写 LF：用字节写入避免 Windows 文本模式把行尾翻成 CRLF。
        stale = write_bytes(
            os.path.join(out_dir, "SHA256SUMS"),
            ("%s  demo-0.9.0-x86_64.tar.gz\n%s  demo_0.9.0_amd64.deb\n"
             % ("a" * 64, "b" * 64)).encode("utf-8"))
        config = self._config('[package]\nchecksums= false\n')
        self.assertIsNone(report.write_checksums(config, out_dir, []))
        self.assertFalse(os.path.exists(stale))

    def test_write_checksums_disabled_keeps_user_manifest(self):
        """不是本工具格式/命名的同名文件按用户文件保留，不误删。"""
        out_dir = os.path.join(self.tmp, "dist")
        os.makedirs(out_dir)
        config = self._config('[package]\nchecksums= false\n')
        digests = "%s  other-tool-1.0.0.tar.gz\n" % ("a" * 64,)
        for content in (
                "manual notes\n",
                "",                                  # 本工具不会写空清单
                digests,                             # 包名不是本项目
                "%s  ../demo-1.0.0.tar.gz\n" % ("a" * 64,),   # 含路径
                "%s  sub/demo-1.0.0.tar.gz\n" % ("a" * 64,),  # 含目录
                "%s demo-1.0.0.tar.gz\n" % ("a" * 64,),  # 单空格，非本工具格式
                "ABCDEF  demo-1.0.0.tar.gz\n",        # 非法摘要
                "%s  demo-1.0.0.tar.gz\r\n" % ("a" * 64,),  # CRLF，非本工具行尾
        ):
            stale = write_bytes(os.path.join(out_dir, "SHA256SUMS"),
                                content.encode("utf-8"))
            self.assertIsNone(report.write_checksums(config, out_dir, []))
            self.assertTrue(os.path.exists(stale), content)

    def test_write_checksums_disabled_keeps_manifest_of_other_project(self):
        """项目改名后旧清单的名字前缀不匹配，保守保留而不是删除。"""
        out_dir = os.path.join(self.tmp, "dist")
        os.makedirs(out_dir)
        stale = write_bytes(
            os.path.join(out_dir, "SHA256SUMS"),
            ("%s  oldname-1.0.0-x86_64.tar.gz\n"
             % ("a" * 64,)).encode("utf-8"))
        config = self._config('[package]\nchecksums= false\n')
        report.write_checksums(config, out_dir, [])
        self.assertTrue(os.path.exists(stale))


    def test_human_size_formats_gigabytes(self):
        """超过 1G 的值按 G 显示。"""
        self.assertEqual("2.0G", report.human_size(2 * 1024 ** 3))

    @posix_only("符号链接是 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_print_manifest_handles_symlink_entry(self):
        """staging 里的符号链接按链接类型输出，不跟随目标。"""
        stage = self._stage()
        write_text(os.path.join(stage, "real.txt"), "content\n")
        os.symlink("real.txt", os.path.join(stage, "link.txt"))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIsNone(report.print_manifest(stage))
        self.assertIn("link.txt", output.getvalue())

    def test_glibc_requirement_skips_non_elf_entries(self):
        """非普通文件与非 ELF 文件被跳过，只统计 ELF。"""
        stage = self._stage()
        os.makedirs(os.path.join(stage, "sub"))
        write_text(os.path.join(stage, "readme.txt"), "text\n")
        write_elf(os.path.join(stage, "app"))
        self.chain.runner.version_info_output = "Name: GLIBC_2.28\n"
        self.assertEqual(((2, 28), 1),
                         report.glibc_requirement(stage, "readelf", commands=self.chain.runner))


if __name__ == "__main__":
    unittest.main()
