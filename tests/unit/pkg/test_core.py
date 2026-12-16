# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.core`` 的单元测试：Packager 公开门面的行为契约。"""

import contextlib
import io
import os
import shutil
import tarfile
import tempfile
import unittest
import unittest.mock as mock
import zipfile


from tests.support.pkg.binaries import (default_install_dir, executable_name,
                                    write_binary)
from tests.support.pkg.elf import write_elf
from tests.support.pkg.fake_command import (tool, use_fake_toolchain,
                                        write_install_effect)
from tests.support.pkg.fake_host import fake_host, use_linux_host
from tests.support.pkg.pe import write_pe
from tests.support.pkg.platform import posix_only
from tests.support.pkg.fs import dist_entries, toml_quote, write_text

from cxx_tools.pkg import Config, ConfigError, PackError, Packager
from cxx_tools.common import host


class TestCore(unittest.TestCase):
    """Packager 的构造校验、打包、清理与公开输出契约。"""

    def setUp(self):
        use_linux_host(self)
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-core-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.binary = write_binary(os.path.join(self.tmp, "prebuilt-app"))
        self.chain = use_fake_toolchain(self, self.tmp)

    def _config(self, text):
        """写一份配置并加载。"""
        return Config(write_text(os.path.join(self.tmp, "cxx_pkg.toml"), text))

    def _prebuilt(self, extra="", package_extra="", install_dir=None,
                  formats='["tar.gz"]'):
        """最小预编译配置：no_build + 指定格式（install_dir 按平台选合法值）。"""
        if install_dir is None:
            install_dir = default_install_dir()
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        return self._config(
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= %s\n'
            "%s%s\n%s" % (toml_quote(self.binary), formats, install_line,
                          package_extra, extra))

    def _archive_member(self):
        """返回包内主程序路径（平台布局不同）。"""
        if host.is_windows():
            return executable_name("demo")
        return "opt/demo/demo"

    def _build_mode(self, extra="", build_extra=""):
        """CMake 构建模式配置（构建产物由假命令副作用写入）。"""
        source = os.path.join(self.tmp, "project")
        if not os.path.isdir(source):
            os.makedirs(source)
            write_text(os.path.join(source, "CMakeLists.txt"), "")
        install_dir = default_install_dir()
        return self._config(
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'system= "cmake"\ninstall= true\nsource= "project"\ntarget= "demo"\n'
            '%s\n[package]\nformats= ["tar.gz"]\ninstall_dir= %s\n%s'
            % (build_extra, toml_quote(install_dir), extra))

    def _dist_entries(self):
        """返回 dist 下的条目名（目录不存在时为空列表）。"""
        return dist_entries(self.tmp)

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，用于模拟工具缺失。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    def test_constructor_missing_name_raises_config_error(self):
        """缺 [project] name 是配置错误。"""
        config = self._config('[project]\nname= ""\n')
        with self.assertRaises(ConfigError):
            Packager(config, commands=self.chain.runner)

    def test_constructor_unsupported_format_raises_config_error(self):
        """不认识的包格式是配置错误。"""
        config = self._prebuilt(formats='["msi"]')
        with self.assertRaises(ConfigError):
            Packager(config, commands=self.chain.runner)

    def test_packager_does_not_accept_format_override(self):
        """输出格式只能来自 [package].formats。"""
        with self.assertRaises(TypeError):
            Packager(self._prebuilt(), formats=["zip"], commands=self.chain.runner)

    def test_constructor_empty_formats_raises_config_error(self):
        """显式空 formats 是配置错误，不回退默认 tar.gz。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= []\n'
            % toml_quote(self.binary))
        with self.assertRaises(ConfigError):
            Packager(config, commands=self.chain.runner)

    def test_constructor_relative_install_dir_raises_config_error(self):
        """install_dir 必须是绝对路径（POSIX）。"""
        config = self._prebuilt(install_dir="",
                                package_extra='install_dir= "relative/path"\n')
        with self.assertRaises(ConfigError):
            Packager(config, commands=self.chain.runner)

    def test_constructor_traversal_install_dir_raises_config_error(self):
        """install_dir 含 .. 或未规范化时是配置错误。"""
        for value in ("/../opt/app", "/opt/../app", "/opt/./app", "/opt//app"):
            config = self._prebuilt(
                install_dir="",
                package_extra='install_dir= %s\n' % toml_quote(value))
            with self.assertRaises(ConfigError, msg=value):
                Packager(config, commands=self.chain.runner)

    def test_run_prebuilt_tar_gz_creates_package(self):
        """预编译入口打包成 tar.gz，归档内是安装目录布局。"""
        outputs = Packager(self._prebuilt(),
                           quiet=True, commands=self.chain.runner).run()
        self.assertEqual(1, len(outputs))
        with tarfile.open(outputs[0], "r:gz") as archive:
            names = archive.getnames()
        self.assertIn(self._archive_member(), names)
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "dist", "SHA256SUMS")))

    def test_run_checksums_disabled_creates_no_sums(self):
        """checksums = false 时不生成 SHA256SUMS。"""
        config = self._prebuilt(
            package_extra='checksums= false\n')
        Packager(config, quiet=True, commands=self.chain.runner).run()
        self.assertFalse(os.path.isfile(
            os.path.join(self.tmp, "dist", "SHA256SUMS")))

    def test_run_checksums_failure_rolls_back_created_packages(self):
        """写 SHA256SUMS 失败时删除本次写出的包，不留没有校验和的半成品。

        ``dist/`` 里运行前已存在的其它产物（本次未请求的格式）必须原样保留：
        回滚范围只有本次 ``created`` 集合。
        """
        dist = os.path.join(self.tmp, "dist")
        os.makedirs(dist)
        unrelated = write_text(
            os.path.join(dist, "demo-0.9.0-x86_64.zip"), "previous-zip")
        with mock.patch("cxx_tools.pkg.report.write_checksums",
                        side_effect=OSError("disk full")):
            with self.assertRaises(PackError) as caught:
                Packager(self._prebuilt(), quiet=True,
                         commands=self.chain.runner).run()
        message = str(caught.exception)
        self.assertIn("SHA256SUMS", message)
        self.assertIn("checksums = false", message)
        self.assertEqual(["demo-0.9.0-x86_64.zip"], os.listdir(dist))
        with open(unrelated, encoding="utf-8") as stream:
            self.assertEqual("previous-zip", stream.read())

    def test_run_checksums_failure_restores_preexisting_same_named_package(self):
        """P2：写 SHA256SUMS 失败时不得丢掉运行前的同名旧产物。

        ``write_packages`` 旧实现成功返回前就删掉了旧产物备份；随后校验和
        写失败的回滚只删本次新包，导致"旧包 + 新包"一起消失。现在备份交给
        core，校验和失败时先删新包再把旧包移回。
        """
        dist = os.path.join(self.tmp, "dist")
        os.makedirs(dist)
        arch = "win64" if host.is_windows() else "x86_64"
        name = "demo-1.0.0-%s.tar.gz" % arch
        previous = os.path.join(dist, name)
        write_text(previous, "previous-successful-run")
        with mock.patch("cxx_tools.pkg.report.write_checksums",
                        side_effect=OSError("disk full")):
            with self.assertRaises(PackError):
                Packager(self._prebuilt(), quiet=True,
                         commands=self.chain.runner).run()
        # 旧产物仍在、内容未被新包替换，且没有留下备份/临时文件。
        self.assertEqual([name], os.listdir(dist))
        with open(previous, encoding="utf-8") as stream:
            self.assertEqual("previous-successful-run", stream.read())

    def test_run_multiple_formats_creates_each_package(self):
        """一次运行可生成多种格式的包。"""
        outputs = Packager(
            self._prebuilt(formats='["tar.gz", "zip"]'), quiet=True, commands=self.chain.runner).run()
        self.assertEqual(2, len(outputs))
        self.assertTrue(zipfile.is_zipfile(outputs[1]))

    def test_run_jobs_config_reaches_build_command(self):
        """[build].jobs 决定传给 cmake 的 --parallel 值（外部 argv 契约）。"""
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call)
                          and "--install" in call.command),
            effect=write_install_effect(default_install_dir(), "demo"))
        Packager(self._build_mode(build_extra="jobs = 3\n"), quiet=True, commands=self.chain.runner).run()
        build = self.chain.runner.command_with("--build")
        self.assertIn("--parallel", build)
        self.assertEqual("3", build[build.index("--parallel") + 1])

    def test_run_build_mode_packages_installed_binary(self):
        """构建模式：安装进 staging 的可执行文件被打进包。"""
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call)
                          and "--install" in call.command),
            effect=write_install_effect(default_install_dir(), "demo"))
        outputs = Packager(self._build_mode(),
                           quiet=True, commands=self.chain.runner).run()
        with tarfile.open(outputs[0], "r:gz") as archive:
            self.assertIn(self._archive_member(), archive.getnames())

    @posix_only("平台不适用: Windows 无 GLIBC 审计")
    def test_run_glibc_limit_exceeded_raises_pack_error(self):
        """GLIBC 需求超限在写包前失败（PackError）。"""
        self.chain.runner.version_info_output = "Name: GLIBC_2.34\n"
        config = self._prebuilt(package_extra='max_glibc= "2.28"\n')
        with self.assertRaises(PackError):
            Packager(config, quiet=True, commands=self.chain.runner).run()

    def _failing_config(self):
        """构造一个会以 PackError 失败的打包配置（平台各自的失败原因）。"""
        if host.is_windows():
            broken = write_pe(os.path.join(self.tmp, "broken.exe"),
                              ["libmissing.dll"])
            return self._config(
                '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
                'no_build= true\nbinary= %s\n\n[package]\n'
                'formats= ["tar.gz"]\ninstall_dir= ""\n'
                % toml_quote(broken))
        self.chain.runner.version_info_output = "Name: GLIBC_2.34\n"
        return self._prebuilt(package_extra='max_glibc= "2.28"\n')

    def test_run_failure_removes_work_dir_by_default(self):
        """失败后默认不留下工作目录。"""
        config = self._failing_config()
        with self.assertRaises(PackError):
            Packager(config, quiet=True, commands=self.chain.runner).run()
        self.assertEqual([], [name for name in self._dist_entries()
                              if os.path.isdir(os.path.join(
                                  self.tmp, "dist", name))])

    def test_run_keep_work_survives_failure(self):
        """keep_work = True 时失败后保留工作目录供检查。"""
        config = self._failing_config()
        with self.assertRaises(PackError):
            Packager(config, quiet=True,
                     keep_work=True, commands=self.chain.runner).run()
        dist = os.path.join(self.tmp, "dist")
        self.assertTrue(any(os.path.isdir(os.path.join(dist, name))
                            for name in os.listdir(dist)))

    def test_run_success_leaves_no_work_dir(self):
        """成功后默认不留下工作目录。"""
        Packager(self._prebuilt(), quiet=True, commands=self.chain.runner).run()
        self.assertEqual([], [name for name in self._dist_entries()
                              if os.path.isdir(os.path.join(
                                  self.tmp, "dist", name))])

    def test_list_package_writes_manifest_but_no_package(self):
        """list_package 只打印 manifest，不生成安装包。"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = Packager(self._prebuilt(),
                              quiet=True, commands=self.chain.runner).list_package()
        self.assertNotEqual("", out.getvalue())
        self.assertIsNone(result)
        names = self._dist_entries()
        self.assertFalse([name for name in names
                          if name.endswith((".tar.gz", ".zip", ".deb",
                                            ".rpm", ".run"))])

    def test_check_config_leaves_no_dist(self):
        """check_config 不创建输出目录。"""
        Packager(self._prebuilt(), commands=self.chain.runner).check_config()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_check_config_rejects_missing_source(self):
        """构建源码目录不存在时预检报配置错误。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "missing-dir"\n')
        with self.assertRaises(ConfigError):
            Packager(config, commands=self.chain.runner).check_config()

    def test_plan_leaves_no_files(self):
        """plan 只打印计划，不创建 dist。"""
        self.assertIsNone(Packager(self._prebuilt(), commands=self.chain.runner).plan())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_run_missing_cmake_is_config_error(self):
        """构建模式缺 cmake 属于工具/配置错误（退出码 2 语义）。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("cmake")
        with self.assertRaises(ConfigError):
            Packager(self._build_mode(), quiet=True, commands=self.chain.runner).run()

    def test_constructor_windows_rejects_linux_install_dir(self):
        """Windows 上包是自包含目录，不允许 Linux 风格 install_dir。"""
        config = self._prebuilt(install_dir="/opt/demo")
        with fake_host(True):
            with self.assertRaises(ConfigError):
                Packager(config, commands=self.chain.runner)

    def test_constructor_windows_rejects_linux_format(self):
        """Windows 上 deb/run/rpm 不在支持格式内。"""
        config = self._prebuilt(install_dir="", formats='["deb"]')
        with fake_host(True):
            with self.assertRaises(ConfigError):
                Packager(config, commands=self.chain.runner)


    def test_constructor_rejects_name_with_path_separators(self):
        """name 含路径分隔符/句点时构造期拒绝（否则包文件名会逃出 dist）。"""
        for name in ("sub/evil", "../evil", "a\\b", "..", "."):
            config = self._config(
                '[project]\nname= %s\nversion= "1.0.0"\n\n[build]\n'
                'no_build= true\nbinary= %s\n\n[package]\n'
                'formats= ["tar.gz"]\ninstall_dir= %s\n'
                % (toml_quote(name), toml_quote(self.binary),
                   toml_quote(default_install_dir() or "/opt/demo")))
            with self.assertRaises(ConfigError, msg=name):
                Packager(config, quiet=True, commands=self.chain.runner)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")),
                             name)

    def test_constructor_rejects_version_with_path_separator(self):
        """version 含路径分隔符时构造期拒绝。"""
        for version in ("../1.0", "1.0/2", ".."):
            config = self._config(
                '[project]\nname= "demo"\nversion= %s\n\n[build]\n'
                'no_build= true\nbinary= %s\n\n[package]\n'
                'formats= ["tar.gz"]\ninstall_dir= %s\n'
                % (toml_quote(version), toml_quote(self.binary),
                   toml_quote(default_install_dir() or "/opt/demo")))
            with self.assertRaises(ConfigError, msg=version):
                Packager(config, quiet=True, commands=self.chain.runner)

    def test_constructor_rejects_windows_invalid_filename_chars(self):
        """Windows 文件名非法字符在构造期拒绝（POSIX 仅路径分隔符受限）。"""
        config = self._config(
            '[project]\nname= "demo:bad"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["zip"]\n'
            % toml_quote(self.binary))
        with fake_host(True):
            with self.assertRaises(ConfigError):
                Packager(config, quiet=True, commands=self.chain.runner)

    def test_constructor_accepts_name_with_spaces(self):
        """包文件名允许空格（SHA256SUMS 的两空格格式已覆盖）。"""
        config = self._config(
            '[project]\nname= "my app"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            'install_dir= %s\n'
            % (toml_quote(self.binary),
               toml_quote(default_install_dir())))
        outputs = Packager(config, quiet=True, commands=self.chain.runner).run()
        self.assertTrue(any("my app" in os.path.basename(path)
                            for path in outputs), outputs)

    @posix_only("deb/rpm 在 Windows 被拒绝，元数据校验只在 POSIX 上可达")
    def test_constructor_rejects_invalid_deb_metadata_before_dist(self):
        """非法 deb 元数据在创建 dist 之前报配置错误。"""
        config = self._config(
            '[project]\nname= "Bad Name"\nversion= "1.0.0"\n\n'
            '[build]\nno_build= true\nbinary= "%s"\n\n'
            '[package]\nformats= ["deb"]\ninstall_dir= "/opt/demo"\n'
            % self.binary)
        with self.assertRaises(ConfigError):
            Packager(config, commands=self.chain.runner)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_constructor_invalid_max_glibc_raises_config_error(self):
        """max_glibc 不是 x.y 形式时拒绝配置。"""
        config = self._prebuilt(package_extra='max_glibc= "latest"\n')
        with self.assertRaises(ConfigError):
            Packager(config, quiet=True, commands=self.chain.runner)

    @posix_only("平台不适用: Windows 的 install_dir 是 staging 根")
    def test_constructor_posix_defaults_install_dir_to_opt_name(self):
        """POSIX 分支：未配置 install_dir 时默认 /opt/<name>（包内布局可观察）。"""
        outputs = Packager(self._prebuilt(install_dir=""),
                           quiet=True, commands=self.chain.runner).run()
        with tarfile.open(outputs[0], "r:gz") as archive:
            self.assertIn("opt/demo/demo", archive.getnames())

    def test_constructor_posix_rejects_relative_install_dir(self):
        """POSIX 分支：install_dir 必须是绝对路径。"""
        config = self._prebuilt(install_dir="",
                                package_extra='install_dir= "relative/path"\n')
        with fake_host(False):
            with self.assertRaises(ConfigError):
                Packager(config, commands=self.chain.runner)

    def test_constructor_posix_rejects_unnormalized_install_dir(self):
        """POSIX 分支：含 .. 或未规范化的 install_dir 是配置错误。"""
        for value in ("/../opt/app", "/opt/../app", "/opt/./app", "/opt//app"):
            config = self._prebuilt(
                install_dir="",
                package_extra='install_dir= %s\n' % toml_quote(value))
            with fake_host(False):
                with self.assertRaises(ConfigError, msg=value):
                    Packager(config, commands=self.chain.runner)

    def test_run_prebuilt_posix_collects_elf_and_audits_glibc(self):
        """POSIX 分支：ELF 依赖收集、Qt 部署与 GLIBC 审计都能走通。"""
        binary = write_elf(os.path.join(self.tmp, "prebuilt-elf"))
        config = self._config(
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            'install_dir= "/opt/demo"\n' % toml_quote(binary))
        with fake_host(False):
            outputs = Packager(config,
                               quiet=True, commands=self.chain.runner).run()
        self.assertEqual(1, len(outputs))

    def test_list_package_posix_prints_manifest(self):
        """POSIX 分支：list_package 也执行 GLIBC 报告与 manifest 输出。"""
        binary = write_elf(os.path.join(self.tmp, "prebuilt-elf-list"))
        config = self._config(
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            'install_dir= "/opt/demo"\n' % toml_quote(binary))
        out = io.StringIO()
        with fake_host(False):
            with contextlib.redirect_stdout(out):
                Packager(config,
                         quiet=True, commands=self.chain.runner).list_package()
        self.assertIn("demo", out.getvalue())

    @posix_only("平台不适用: Windows 上 PE 才是合法入口")
    def test_run_prebuilt_non_native_binary_is_config_error(self):
        """POSIX 分支：预编译入口不是 ELF 时按配置错误报出。"""
        foreign = write_pe(os.path.join(self.tmp, "windows-app.exe"), [])
        config = self._config(
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            'install_dir= "/opt/demo"\n' % toml_quote(foreign))
        with fake_host(False):
            with self.assertRaises(ConfigError):
                Packager(config, quiet=True, commands=self.chain.runner).run()

    @posix_only("平台不适用: Windows 上 PE 才是合法入口")
    def test_run_built_non_native_binary_is_pack_error(self):
        """POSIX 分支：构建产物不是 ELF 时按打包错误报出。"""
        def write_foreign_install(call):
            root = call.env.get("DESTDIR") or call.env.get("INSTALL_ROOT")
            relative = default_install_dir().lstrip("/")
            write_pe(os.path.join(root, relative, "demo"), [])

        self.chain.runner.expect(
            lambda call: (tool("cmake")(call)
                          and "--install" in call.command),
            effect=write_foreign_install)
        with fake_host(False):
            with self.assertRaises(PackError):
                Packager(self._build_mode(), quiet=True, commands=self.chain.runner).run()

    def test_run_filesystem_error_is_pack_error(self):
        """操作中的文件系统错误收敛为 PackError（不泄漏 OSError）。"""
        packager = Packager(self._prebuilt(), quiet=True, commands=self.chain.runner)
        with mock.patch("cxx_tools.pkg.core._write_packages_transaction",
                        side_effect=OSError("disk full")):
            with self.assertRaises(PackError):
                packager.run()

    def test_cleanup_failure_warns_and_keeps_result(self):
        """清理工作目录失败只告警，不影响已完成的包。"""
        packager = Packager(self._prebuilt(), quiet=True, commands=self.chain.runner)
        errors = io.StringIO()
        with mock.patch("cxx_tools.pkg.core.remove_tree",
                        side_effect=OSError("locked")):
            with contextlib.redirect_stderr(errors):
                outputs = packager.run()
        self.assertEqual(1, len(outputs))
        self.assertIn("cannot remove work dir", errors.getvalue())

    def test_work_dir_creation_failure_is_config_error(self):
        """工作目录无法创建时按配置/路径错误报出（退出码 2 语义）。"""
        packager = Packager(self._prebuilt(), quiet=True, commands=self.chain.runner)
        with mock.patch("cxx_tools.pkg.core.tempfile.mkdtemp",
                        side_effect=OSError("no space")):
            with self.assertRaises(ConfigError):
                packager.run()


if __name__ == "__main__":
    unittest.main()
