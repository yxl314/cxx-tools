# -*- coding: utf-8 -*-
"""链接安全与失败回滚的复合流程集成测试。

覆盖第二轮狩猎的两条缺陷：

- P-K3：构建/安装规则把绝对符号链接装进 staging 时，包内不能出现构建机
  绝对路径（也不能把宿主文件内容静默打进包）；相对链接必须各格式一致保留。
- P-K7：失败运行不能覆盖/截断运行开始前就存在的同名旧产物。
"""

import os
import shutil
import tarfile
import tempfile
import unittest
import zipfile


from tests.support.pkg.elf import write_elf
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fake_host import use_linux_host
from tests.support.pkg.fs import toml_quote, write_text
from tests.support.pkg.platform import posix_only

from cxx_tools.pkg import Config, ConfigError, Packager, PackError


class _PackagingFixture(unittest.TestCase):
    """假工具链 + 最小 CMake 工程/预编译产物。"""

    def setUp(self):
        use_linux_host(self)
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-links-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.source = os.path.join(self.tmp, "project")
        os.makedirs(self.source)
        write_text(os.path.join(self.source, "CMakeLists.txt"), "")
        self.dist = os.path.join(self.tmp, "dist")

    def _config(self, formats):
        """写一份 CMake 构建 + 强制安装的配置。"""
        path = write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'system= "cmake"\ninstall= true\nsource= "project"\n'
            'target= "demo"\n\n[package]\nformats= ["%s"]\n'
            'install_dir= "/opt/demo"\n' % '", "'.join(formats))
        return Config(path)

    def _expect_install(self, link_factory=None):
        """登记 cmake --install：装出主程序，可选创建一个 staging 链接。

        Args:
            link_factory (callable | None): ``(share_dir) -> None``，在 staging
                的 share 目录里创建链接。
        """
        def effect(call):
            root = call.env["DESTDIR"]
            app_dir = os.path.join(root, "opt", "demo")
            os.makedirs(app_dir, exist_ok=True)
            write_elf(os.path.join(app_dir, "demo"))
            share = os.path.join(app_dir, "share")
            os.makedirs(share, exist_ok=True)
            if link_factory is not None:
                link_factory(share)

        self.chain.runner.expect(
            lambda call: ("--install" in call.command and
                          os.path.basename(call.command[0]) == "cmake"),
            effect=effect)


@posix_only("符号链接与 tar.gz/deb/rpm 格式语义只在 POSIX 上适用")
class TestStagingAbsoluteLinks(_PackagingFixture):
    """P-K3：绝对符号链接不得进入包。"""

    def test_host_absolute_link_fails_before_writing_package(self):
        """指向安装树之外的主机绝对链接让打包失败，且不产出包。"""
        self._expect_install(
            lambda share: os.symlink("/etc/hostname",
                                     os.path.join(share, "abs_link")))
        with self.assertRaises(PackError) as caught:
            Packager(self._config(["tar.gz"]), quiet=True,
                     commands=self.chain.runner).run()
        message = str(caught.exception)
        self.assertIn("absolute symbolic link", message)
        self.assertIn("self-contained", message)
        self.assertFalse([name for name in os.listdir(self.dist)
                          if name.endswith(".tar.gz")])

    def test_relative_link_is_kept_without_host_paths(self):
        """相对链接在 tar.gz/zip 里保留为链接，包内没有构建机绝对路径。"""
        def create_links(share):
            """写实体文件与两条相对链接（含悬空相对链接）。"""
            write_text(os.path.join(share, "real.txt"), "payload\n")
            os.symlink("real.txt", os.path.join(share, "rel_link"))
            os.symlink("../share/real.txt",
                       os.path.join(share, "rel_up_link"))

        self._expect_install(create_links)
        outputs = Packager(self._config(["tar.gz", "zip"]), quiet=True,
                           commands=self.chain.runner).run()
        self.assertEqual(2, len(outputs))
        tar_path = [path for path in outputs if path.endswith(".tar.gz")][0]
        with tarfile.open(tar_path, "r:gz") as archive:
            link = archive.getmember("opt/demo/share/rel_link")
            self.assertTrue(link.issym())
            self.assertEqual("real.txt", link.linkname)
            names = archive.getnames()
        self.assertIn("opt/demo/share/real.txt", names)
        zip_path = [path for path in outputs if path.endswith(".zip")][0]
        with zipfile.ZipFile(zip_path) as archive:
            info = archive.getinfo("opt/demo/share/rel_link")
            self.assertEqual(0o120000, (info.external_attr >> 16) & 0o170000)
            self.assertEqual(b"real.txt", archive.read(
                "opt/demo/share/rel_link"))
        for path in outputs:
            with open(path, "rb") as stream:
                data = stream.read()
            self.assertNotIn(b"/etc/hostname", data)


@posix_only("rpm 格式与 POSIX 包名/架构语义只在 POSIX 上适用")
class TestFailureKeepsOldArtifacts(_PackagingFixture):
    """P-K7：失败运行不改动同名旧产物。"""

    def _prebuilt_config(self, formats):
        """写一份预编译入口配置（避免真实构建）。"""
        binary = write_elf(os.path.join(self.tmp, "prebuilt"))
        path = write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["%s"]\n'
            'install_dir= "/opt/demo"\n'
            % ('"%s"' % binary.replace("\\", "/"),
               '", "'.join(formats)))
        return Config(path)

    def test_failure_restores_preexisting_package(self):
        """tar.gz 成功替换后 rpm 失败：旧 tar.gz 原样恢复、无残留文件。"""
        self.chain.bin.remove("rpmbuild")
        # 工具缺失要用收窄后的 PATH 模拟：真实 PATH 上可能装着 rpmbuild。
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir
        os.makedirs(self.dist)
        old = os.path.join(self.dist, "demo-1.0.0-x86_64.tar.gz")
        write_text(old, "OLD_ARTIFACT_SENTINEL")
        with self.assertRaises(ConfigError):
            Packager(self._prebuilt_config(["tar.gz", "rpm"]), quiet=True,
                     commands=self.chain.runner).run()
        with open(old, encoding="utf-8") as stream:
            self.assertEqual("OLD_ARTIFACT_SENTINEL", stream.read())
        self.assertEqual(["demo-1.0.0-x86_64.tar.gz"], os.listdir(self.dist))


@posix_only("符号链接与 tar.gz/zip 格式语义只在 POSIX 上适用")
class TestExtraDirsLinks(unittest.TestCase):
    """R3P-2：``[package].dirs`` 源树的链接策略与 staging 契约一致。"""

    def setUp(self):
        use_linux_host(self)
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-extra-links-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.binary = write_elf(os.path.join(self.tmp, "prebuilt"))
        self.source = os.path.join(self.tmp, "data")
        os.makedirs(self.source)
        self.dist = os.path.join(self.tmp, "dist")

    def _config(self, formats):
        """写一份预编译入口 + package.dirs 的配置。"""
        path = write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["%s"]\n'
            'install_dir= "/opt/demo"\ndirs= [%s]\n'
            % (toml_quote(self.binary), '", "'.join(formats),
               toml_quote(self.source + ":share/data")))
        return Config(path)

    def _package(self, formats):
        """用真实 Packager 流程打指定格式。"""
        return Packager(self._config(formats), quiet=True,
                        commands=self.chain.runner).run()

    def test_absolute_link_in_dirs_source_is_rejected(self):
        """源树里的绝对链接让打包在写包前失败，宿主文件不进任何格式。"""
        os.symlink("/etc/hostname", os.path.join(self.source, "abs_bad"))
        write_text(os.path.join(self.source, "target.txt"), "payload\n")
        with self.assertRaises(ConfigError) as caught:
            self._package(["tar.gz", "zip"])
        message = str(caught.exception)
        self.assertIn("absolute symbolic link", message)
        self.assertIn("self-contained", message)
        self.assertFalse(os.path.isdir(self.dist) and [
            name for name in os.listdir(self.dist)
            if name.endswith((".tar.gz", ".zip"))])

    def test_relative_link_is_kept_in_tar_gz_and_zip(self):
        """相对链接在 package.dirs 复制后仍是链接，各格式一致保留。"""
        write_text(os.path.join(self.source, "target.txt"), "payload\n")
        os.symlink("target.txt", os.path.join(self.source, "rel_link"))
        outputs = self._package(["tar.gz", "zip"])
        self.assertEqual(2, len(outputs))
        tar_path = [path for path in outputs if path.endswith(".tar.gz")][0]
        with tarfile.open(tar_path, "r:gz") as archive:
            member = archive.getmember("share/data/rel_link")
            self.assertTrue(member.issym())
            self.assertEqual("target.txt", member.linkname)
        zip_path = [path for path in outputs if path.endswith(".zip")][0]
        with zipfile.ZipFile(zip_path) as archive:
            info = archive.getinfo("share/data/rel_link")
            self.assertEqual(0o120000, (info.external_attr >> 16) & 0o170000)
            self.assertEqual(b"target.txt",
                             archive.read("share/data/rel_link"))


if __name__ == "__main__":
    unittest.main()
