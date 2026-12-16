# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.common`` 的单元测试：归档权限位与 staging 写入。"""

import os
import shutil
import tarfile
import tempfile
import unittest
from unittest import mock


from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fs import write_text
from tests.support.pkg.platform import posix_only

from cxx_tools.pkg import ConfigError, PackError
from cxx_tools.pkg.formats import (FORMATS, _commit_packages,
                                   _write_packages_transaction,
                                   write_packages)
from cxx_tools.pkg.formats.common import (add_stage, archive_entry_mode,
                                          atomic_output, payload_tar)
from tests.support.pkg.fake_command import FakeCommandRunner

from cxx_tools.pkg.formats.context import PackageContext


class TestCommon(unittest.TestCase):
    """POSIX/Windows 两套权限位规则与归档写入。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-common-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.stage, "data"))
        write_text(os.path.join(self.stage, "app"), "app\n")
        write_text(os.path.join(self.stage, "data", "a.bin"), "bin\n")

    def _context(self):
        """构造最小打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.tmp,
                              self.tmp, "/opt/demo",
                              ("x86_64", "amd64", "x86_64"),
                              commands=FakeCommandRunner())

    @posix_only("权限位来自 POSIX stat")
    def test_archive_entry_mode_uses_posix_stat_mode(self):
        """POSIX 上权限位取源文件真实模式。"""
        path = os.path.join(self.stage, "data", "a.bin")
        os.chmod(path, 0o600)
        self.assertEqual(0o600, archive_entry_mode(path, "data/a.bin"))

    def test_archive_entry_mode_windows_fixes_executable_mode(self):
        """Windows 上 .exe 固定 0755，其余固定 0644（不读 stat）。"""
        with fake_host(True):
            self.assertEqual(0o755,
                             archive_entry_mode("missing.exe", "app.exe"))
            self.assertEqual(0o644,
                             archive_entry_mode("missing.bin", "data.bin"))

    def test_add_stage_adds_sorted_stage_entries(self):
        """归档条目按 stage 根目录内容排序写入。"""
        archive_path = os.path.join(self.tmp, "out.tar")
        with tarfile.open(archive_path, "w") as archive:
            add_stage(self._context(), archive)
        with tarfile.open(archive_path, "r") as archive:
            names = archive.getnames()
        self.assertIn("app", names)
        self.assertIn("data/a.bin", names)

    def test_payload_tar_creates_payload_archive(self):
        """payload_tar 在 work_dir 生成含 staging 内容的压缩包。"""
        payload = payload_tar(self._context())
        self.assertTrue(os.path.isfile(payload))
        with tarfile.open(payload, "r:gz") as archive:
            self.assertIn("app", archive.getnames())

    @posix_only("属主来自 POSIX stat；Windows 没有 uid/gid 语义")
    def test_payload_tar_normalizes_owner_to_root(self):
        """.run 的安装 payload 记录 root:root，不带构建用户 uid/gid。"""
        payload = payload_tar(self._context())
        with tarfile.open(payload, "r:gz") as archive:
            members = archive.getmembers()
        self.assertTrue(members)
        for member in members:
            self.assertEqual(0, member.uid, member.name)
            self.assertEqual(0, member.gid, member.name)
            self.assertEqual("root", member.uname, member.name)
            self.assertEqual("root", member.gname, member.name)

    @posix_only("属主来自 POSIX stat；Windows 没有 uid/gid 语义")
    def test_add_stage_keeps_source_owner_by_default(self):
        """普通 tar.gz 归档保留源属主（只有 .run payload 才归一为 root）。"""
        archive_path = os.path.join(self.tmp, "plain.tar")
        with tarfile.open(archive_path, "w") as archive:
            add_stage(self._context(), archive)
        with tarfile.open(archive_path, "r") as archive:
            member = archive.getmember("app")
        self.assertEqual(
            os.stat(os.path.join(self.stage, "app")).st_uid, member.uid)


    def test_write_packages_unsupported_format_raises_config_error(self):
        """请求不支持的格式时收敛为 ConfigError。"""
        from cxx_tools.pkg import ConfigError

        with self.assertRaises(ConfigError):
            write_packages(self._context(), ["msi"])


class TestWritePackagesRollback(unittest.TestCase):
    """多格式写出失败时回滚本次产物（P3-3）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-rollback-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.stage, "opt", "demo"))
        write_text(os.path.join(self.stage, "opt", "demo", "app"), "app\n")
        self.out = os.path.join(self.tmp, "dist")
        os.makedirs(self.out)
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)
        self.chain = use_fake_toolchain(self, self.tmp)
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    def _context(self):
        """构造指向独立 out/work 的打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.work,
                              self.out, "/opt/demo",
                              ("x86_64", "amd64", "x86_64"),
                              commands=self.chain.runner)

    def test_write_packages_removes_outputs_when_later_format_fails(self):
        """后面的格式失败时，前面已写出的包会被删除。"""
        self.chain.bin.remove("rpmbuild")
        tar_path = os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz")
        with self.assertRaises(ConfigError):
            write_packages(self._context(), ["tar.gz", "rpm"])
        self.assertFalse(os.path.exists(tar_path))
        self.assertEqual([], os.listdir(self.out))

    def test_write_packages_removes_partially_written_current_output(self):
        """正在写的格式中途失败时，其半成品输出也会被删除。"""

        def exploding_writer(ctx):
            """写一个半成品文件后失败，模拟写到一半的格式。"""
            write_text(os.path.join(ctx.out_dir,
                                    "demo-1.0.0-x86_64.zip"), "partial")
            raise PackError("boom")

        with mock.patch.dict(FORMATS, {"zip": exploding_writer}):
            with self.assertRaises(PackError):
                write_packages(self._context(), ["tar.gz", "zip"])
        self.assertEqual([], os.listdir(self.out))

    def test_write_packages_restores_preexisting_when_later_format_fails(self):
        """P-K7：前面格式已成功替换旧产物，后面失败也要把旧产物原样恢复。"""
        self.chain.bin.remove("rpmbuild")
        tar_path = os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz")
        write_text(tar_path, "previous-run")
        with self.assertRaises(ConfigError):
            write_packages(self._context(), ["tar.gz", "rpm"])
        with open(tar_path, encoding="utf-8") as stream:
            self.assertEqual("previous-run", stream.read())
        self.assertEqual(["demo-1.0.0-x86_64.tar.gz"], os.listdir(self.out))

    def test_write_packages_success_replaces_old_artifact_without_leftovers(self):
        """P-K7：成功运行原子替换旧产物，不留临时/备份文件。"""
        tar_path = os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz")
        write_text(tar_path, "previous-run")
        outputs = write_packages(self._context(), ["tar.gz"])
        self.assertEqual([tar_path], outputs)
        self.assertEqual(["demo-1.0.0-x86_64.tar.gz"], os.listdir(self.out))
        with open(tar_path, "rb") as stream:
            self.assertNotEqual(b"previous-run", stream.read())

    def test_write_packages_failure_leaves_no_temporary_files(self):
        """P-K7：失败运行不在 out_dir 留下 .tmp/.old 等残留。"""
        self.chain.bin.remove("rpmbuild")
        with self.assertRaises(ConfigError):
            write_packages(self._context(), ["tar.gz", "rpm"])
        self.assertEqual([], os.listdir(self.out))

    def test_write_packages_keeps_preexisting_artifacts(self):
        """本次运行前已存在的同名旧产物在失败时保留，不被回滚误删。"""
        self.chain.bin.remove("rpmbuild")
        tar_path = os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz")
        write_text(tar_path, "previous-run")
        with self.assertRaises(ConfigError):
            write_packages(self._context(), ["rpm", "tar.gz"])
        with open(tar_path, encoding="utf-8") as stream:
            self.assertEqual("previous-run", stream.read())

    def test_transaction_defers_backup_cleanup_to_caller(self):
        """P2：内部事务入口成功返回时旧产物备份仍保留，由调用方提交。

        这样写 SHA256SUMS 失败时上层还能把运行前的同名旧产物移回；公开的
        ``write_packages`` 成功后会立刻提交（保持原有 API 行为）。
        """
        tar_path = os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz")
        write_text(tar_path, "previous-run")
        outputs, backups = _write_packages_transaction(
            self._context(), ["tar.gz"])
        self.assertEqual([tar_path], outputs)
        self.assertEqual([tar_path], list(backups))
        # 备份仍在磁盘上（隐藏的 .old 文件），旧内容可恢复。
        self.assertTrue(os.path.isfile(backups[tar_path]))
        with open(backups[tar_path], encoding="utf-8") as stream:
            self.assertEqual("previous-run", stream.read())
        _commit_packages(backups)
        self.assertFalse(os.path.exists(backups[tar_path]))
        self.assertEqual(["demo-1.0.0-x86_64.tar.gz"], os.listdir(self.out))

    def test_write_packages_rejects_unsupported_format_before_writing(self):
        """格式名先整体校验：不支持的格式出现在列表里时不写任何文件。"""
        with self.assertRaises(ConfigError):
            write_packages(self._context(), ["tar.gz", "msi"])
        self.assertEqual([], os.listdir(self.out))

    def test_write_packages_backup_failure_keeps_preexisting_artifacts(self):
        """备份旧产物阶段中途失败时，全部旧产物原样保留、不留备份残留。

        回滚既不能丢掉"已经搬到备份名"的旧产物，也不能删掉"还没轮到备份、
        仍是运行前产物"的那个文件。
        """
        tar_path = os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz")
        zip_path = os.path.join(self.out, "demo-1.0.0-x86_64.zip")
        write_text(tar_path, "previous-tar")
        write_text(zip_path, "previous-zip")
        real_replace = os.replace
        calls = {"count": 0}

        def flaky_replace(source, destination):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("simulated backup failure")
            return real_replace(source, destination)

        with mock.patch("cxx_tools.pkg.formats.os.replace",
                        side_effect=flaky_replace):
            with self.assertRaises(OSError):
                write_packages(self._context(), ["tar.gz", "zip"])
        self.assertEqual(
            ["demo-1.0.0-x86_64.tar.gz", "demo-1.0.0-x86_64.zip"],
            sorted(os.listdir(self.out)))
        with open(tar_path, encoding="utf-8") as stream:
            self.assertEqual("previous-tar", stream.read())
        with open(zip_path, encoding="utf-8") as stream:
            self.assertEqual("previous-zip", stream.read())


class TestAtomicOutput(unittest.TestCase):
    """P-K7：atomic_output 先写临时文件、成功后原子替换。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-atomic-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.out = os.path.join(self.tmp, "dist")
        os.makedirs(self.out)

    def _context(self):
        """构造最小打包上下文（stage 内容与本用例无关）。"""
        return PackageContext("demo", "1.0.0", self.tmp, self.tmp,
                              self.out, "/opt/demo",
                              ("x86_64", "amd64", "x86_64"),
                              commands=FakeCommandRunner())

    def test_success_replaces_final_path(self):
        """成功时临时文件被替换成最终产物，目录里没有残留。"""
        ctx = self._context()
        with atomic_output(ctx, "tar.gz") as temporary:
            write_text(temporary, "payload")
            self.assertNotEqual(
                os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz"),
                temporary)
        self.assertEqual(["demo-1.0.0-x86_64.tar.gz"],
                         os.listdir(self.out))
        with open(os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz"),
                  encoding="utf-8") as stream:
            self.assertEqual("payload", stream.read())

    def test_failure_keeps_old_artifact_and_removes_temporary(self):
        """失败时旧产物不动、临时文件被清理。"""
        ctx = self._context()
        final = os.path.join(self.out, "demo-1.0.0-x86_64.tar.gz")
        write_text(final, "previous-run")
        with self.assertRaises(RuntimeError):
            with atomic_output(ctx, "tar.gz") as temporary:
                write_text(temporary, "partial")
                raise RuntimeError("boom")
        self.assertEqual(["demo-1.0.0-x86_64.tar.gz"],
                         os.listdir(self.out))
        with open(final, encoding="utf-8") as stream:
            self.assertEqual("previous-run", stream.read())


if __name__ == "__main__":
    unittest.main()
