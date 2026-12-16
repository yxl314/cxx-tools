# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.stage.stager`` 的单元测试：安装暂存、额外文件与 RPATH。"""

import os
import shutil
import tempfile
import unittest
from unittest import mock


from tests.support.pkg.binaries import (default_install_dir, executable_name,
                                    write_binary)
from tests.support.pkg.elf import (build_static_pie, write_elf,
                                   write_elf_bytes)
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import ensure_parent, toml_quote, write_text
from tests.support.pkg.platform import posix_only, requires_symlinks

from cxx_tools.pkg import Config, ConfigError, PackError
from cxx_tools.common import host
from cxx_tools.pkg.stage import stager as stager_module
from cxx_tools.pkg.stage.stager import Stager


class TestStager(unittest.TestCase):
    """Stager 的公开方法：暂存布局、可执行文件定位、额外文件与 RPATH。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-stager-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.root = os.path.join(self.tmp, "stage")

    def _config(self, text):
        """写一份配置并加载。"""
        return Config(write_text(os.path.join(self.tmp, "cxx_pkg.toml"), text))

    def _extra_config(self, filename, destination="etc/app.conf"):
        """写 package.files 把 <tmp>/<filename> 复制到 staging 目标路径。

        Args:
            filename (str): 临时根目录下的源文件名。
            destination (str): staging 内的目标路径。

        Returns:
            Config: 已加载的配置。
        """
        source = write_text(os.path.join(self.tmp, filename), "x")
        return self._config(
            '[project]\nname= "demo"\n\n[package]\nfiles= [%s]\n'
            % toml_quote(source + ":" + destination))

    def _stager_with_app(self):
        """建 staging 并放入主程序，返回 ``(stager, app)``。"""
        stager = self._stager("/opt/demo")
        app = write_binary(os.path.join(stager.app_dir,
                                        executable_name("demo")))
        os.makedirs(stager.plugin_dir)
        return stager, app

    def _stager(self, install_dir=None):
        """构造 Stager 并创建 staging 根目录（默认按平台选合法安装目录）。"""
        if install_dir is None:
            install_dir = default_install_dir()
        stager = Stager(self.root, install_dir, commands=self.chain.runner)
        if not os.path.isdir(self.root):
            os.makedirs(self.root)
        return stager

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，用于模拟工具缺失。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    def test_init_builds_install_layout_paths(self):
        """Stager 按 install_dir 派生 app/lib/plugin 目录（平台语义不同）。"""
        stager = self._stager()
        self.assertEqual(self.root, stager.root)
        if stager.install_dir:
            expected_app = os.path.join(self.root,
                                        *stager.install_dir.lstrip("/").split("/"))
        else:
            expected_app = self.root
        self.assertEqual(expected_app, stager.app_dir)
        self.assertEqual(os.path.join(stager.app_dir, "lib"), stager.lib_dir)
        self.assertEqual(os.path.join(stager.app_dir, "plugins"),
                         stager.plugin_dir)

    def test_init_windows_empty_install_dir_means_staging_root(self):
        """Windows 包是自包含 staging：空 install_dir 时应用目录就是根。"""
        if not host.is_windows():
            self.skipTest("平台不适用: 仅 Windows 的空 install_dir 语义")
        stager = Stager(self.root, "", commands=self.chain.runner)
        self.assertEqual(self.root, stager.app_dir)

    def test_init_rejects_escaping_install_dir(self):
        """install_dir 逃出 staging 根目录是配置错误。"""
        with fake_host(False):
            with self.assertRaises(ConfigError):
                Stager(self.root, "/../outside", commands=self.chain.runner)

    def test_prepare_creates_app_dir_and_cleans_previous(self):
        """prepare 清空旧 staging 并重建应用目录。"""
        os.makedirs(self.root)
        write_text(os.path.join(self.root, "stale.txt"), "old")
        stager = Stager(self.root, "/opt/demo", commands=self.chain.runner)
        stager.prepare()
        self.assertTrue(os.path.isdir(stager.app_dir))
        self.assertFalse(os.path.exists(os.path.join(self.root, "stale.txt")))

    def test_locate_app_finds_direct_candidate(self):
        """install_dir 根下的可执行文件直接命中。"""
        stager = self._stager()
        if not os.path.isdir(stager.app_dir):
            os.makedirs(stager.app_dir)
        app = write_binary(os.path.join(stager.app_dir, executable_name("demo")))
        self.assertEqual(app, stager.locate_app(["demo"]))

    def test_locate_app_finds_bin_candidate(self):
        """install_dir/bin 下的可执行文件被找到。"""
        stager = self._stager()
        os.makedirs(os.path.join(stager.app_dir, "bin"))
        app = write_binary(os.path.join(stager.app_dir, "bin", executable_name("demo")))
        self.assertEqual(app, stager.locate_app(["demo"]))

    def test_locate_app_finds_nested_candidate(self):
        """install_dir 内任意深度的可执行文件被找到。"""
        stager = self._stager()
        os.makedirs(os.path.join(stager.app_dir, "sbin"))
        app = write_binary(os.path.join(stager.app_dir, "sbin",
                                       executable_name("demo")))
        os.chmod(app, 0o755)
        self.assertEqual(app, stager.locate_app(["demo"]))

    @posix_only("install_dir 之外按名查找对应 POSIX qmake 布局")
    def test_locate_app_finds_outside_install_dir_by_name(self):
        """安装规则装到 install_dir 之外时按目标名在整个 staging 查找。"""
        stager = self._stager()
        path = os.path.join(self.root, "usr", "local", "bin", "demo")
        app = write_elf(path)
        os.chmod(app, 0o755)
        self.assertEqual(app, stager.locate_app(["demo"]))

    def test_locate_app_missing_raises_pack_error(self):
        """staging 中没有可执行文件时报 PackError。"""
        stager = self._stager()
        if not os.path.isdir(stager.app_dir):
            os.makedirs(stager.app_dir)
        with self.assertRaises(PackError):
            stager.locate_app(["demo"])

    def test_copy_extra_copies_file_to_destination(self):
        """package.files 的源文件被复制到 staging 目标路径。"""
        stager = self._stager()
        stager.copy_extra(self._extra_config("config.toml"))
        self.assertTrue(os.path.isfile(
            os.path.join(self.root, "etc", "app.conf")))
        self.assertEqual(["/etc/app.conf"], stager.extra_paths)

    def test_split_extra_item_posix_source_with_colon(self):
        """POSIX 源文件名含冒号时按"源存在"的切分点拆分。"""
        with fake_host(False):
            source, destination = stager_module._split_extra_item(
                "/tmp/a:b.txt:etc/x",
                lambda value: value == "/tmp/a:b.txt")
        self.assertEqual("/tmp/a:b.txt", source)
        self.assertEqual("etc/x", destination)

    def test_split_extra_item_posix_multiple_colons(self):
        """POSIX 源路径含多个冒号时从右往左找存在的源。"""
        with fake_host(False):
            source, destination = stager_module._split_extra_item(
                "/tmp/a:b:c.txt:etc/x",
                lambda value: value == "/tmp/a:b:c.txt")
        self.assertEqual("/tmp/a:b:c.txt", source)
        self.assertEqual("etc/x", destination)

    def test_split_extra_item_posix_falls_back_to_first_colon(self):
        """没有候选源存在时退回第一个冒号，由调用方报源不存在。"""
        with fake_host(False):
            source, destination = stager_module._split_extra_item(
                "/tmp/a:b.txt:etc/x", lambda value: False)
        self.assertEqual("/tmp/a", source)
        self.assertEqual("b.txt:etc/x", destination)

    def test_split_extra_item_windows_drive_source(self):
        """Windows 盘符冒号不是分隔符：按盘符之后的冒号拆分。"""
        with fake_host(True):
            source, destination = stager_module._split_extra_item(
                "C:\\data\\app.bin:etc/x", lambda value: True)
        self.assertEqual("C:\\data\\app.bin", source)
        self.assertEqual("etc/x", destination)

    def test_split_extra_item_windows_drive_destination_stays_in_destination(self):
        """R3P-4：目标里的盘符冒号不能被当成"最后一个冒号"吃掉源路径。"""
        with fake_host(True):
            source, destination = stager_module._split_extra_item(
                "data.txt:C:/Windows/Temp/escapeA.txt", lambda value: True)
        self.assertEqual("data.txt", source)
        self.assertEqual("C:/Windows/Temp/escapeA.txt", destination)

    def test_split_extra_item_windows_unc_destination_stays_in_destination(self):
        """R3P-4：UNC 目标完整留在目标部分，不被当成源路径的一部分。"""
        with fake_host(True):
            source, destination = stager_module._split_extra_item(
                "data.txt:\\\\server\\share\\escapeB.txt",
                lambda value: True)
        self.assertEqual("data.txt", source)
        self.assertEqual("\\\\server\\share\\escapeB.txt", destination)

    @posix_only("POSIX 允许文件名含冒号；Windows 文件系统不允许")
    def test_copy_extra_posix_source_with_colon(self):
        """package.files 的 POSIX 源文件名含冒号时能正确定位并复制。"""
        stager = self._stager()
        stager.copy_extra(self._extra_config("a:b.txt"))
        self.assertTrue(os.path.isfile(
            os.path.join(self.root, "etc", "app.conf")))

    @posix_only("POSIX 允许文件名含冒号；Windows 文件系统不允许")
    def test_copy_extra_posix_colon_source_still_rejects_escape(self):
        """含冒号源文件的配置仍会拒绝逃出 staging 的目标。"""
        stager = self._stager()
        config = self._extra_config("a:b.txt", "../outside")
        with self.assertRaises(ConfigError):
            stager.copy_extra(config)

    def test_copy_extra_directory_copies_tree(self):
        """package.dirs 的目录被递归复制。"""
        source = os.path.join(self.tmp, "data")
        ensure_parent(os.path.join(source, "nested", "file.txt"))
        write_text(os.path.join(source, "nested", "file.txt"), "x")
        stager = self._stager()
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\ndirs= [%s]\n'
            % toml_quote(source + ":share/demo"))
        stager.copy_extra(config)
        self.assertTrue(os.path.isfile(
            os.path.join(self.root, "share", "demo", "nested", "file.txt")))

    def test_copy_extra_directory_falls_back_when_windows_copytree_fails(self):
        """V9：Windows 建链接失败时 copytree 抛 OSError → 退回 copy_tree。

        非管理员/未开开发者模式的 Windows 上 ``copytree(symlinks=True)`` 会
        因无法创建符号链接抛 OSError；该分支此前调用未导入的 ``copy_tree``，
        直接以 NameError 穿透 CLI。这里模拟 Windows + copytree 失败，断言
        回退复制确实产出目标文件。
        """
        source = os.path.join(self.tmp, "data")
        os.makedirs(source)
        write_text(os.path.join(source, "file.txt"), "payload")
        destination = os.path.join(self.root, "share", "data")
        with fake_host(True), mock.patch.object(
                stager_module.shutil, "copytree",
                side_effect=OSError("cannot create symbolic link")):
            stager_module._copy_extra_tree(source, destination)
        with open(os.path.join(destination, "file.txt"),
                  encoding="utf-8") as stream:
            self.assertEqual("payload", stream.read())

    def test_copy_extra_trailing_slash_keeps_basename(self):
        """目标以 / 结尾时按源文件名拼接。"""
        stager = self._stager()
        stager.copy_extra(self._extra_config("payload.txt", "share/"))
        self.assertTrue(os.path.isfile(
            os.path.join(self.root, "share", "payload.txt")))

    def test_copy_extra_escape_raises_config_error(self):
        """目标含 .. 逃出 staging 根目录是配置错误。"""
        stager = self._stager()
        config = self._extra_config("payload.txt", "../outside")
        with self.assertRaises(ConfigError):
            stager.copy_extra(config)

    def test_copy_extra_missing_source_raises_config_error(self):
        """源文件不存在是配置错误。"""
        stager = self._stager()
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'files= ["/definitely/missing:etc/app.conf"]\n')
        with self.assertRaises(ConfigError):
            stager.copy_extra(config)

    def test_copy_extra_empty_source_raises_config_error(self):
        """``files = [":dest"]`` 的空源是配置错误，不能解析成项目根。

        空源会被 ``resolve(root, "")`` 解析成项目根：staging 不在项目根内时
        整个项目树会被静默复制进包；在项目根内时报出的又是"源包含 staging"
        这种与配置笔误无关的信息。
        """
        project = os.path.join(self.tmp, "project")
        os.makedirs(project)
        write_text(os.path.join(project, "CMakeLists.txt"), "")
        config = Config(write_text(
            os.path.join(project, "cxx_pkg.toml"),
            '[project]\nname= "demo"\n\n[package]\nfiles= [":copied"]\n'))
        stager = self._stager()
        with self.assertRaises(ConfigError) as caught:
            stager.copy_extra(config)
        self.assertIn("source", str(caught.exception))
        self.assertFalse(os.path.exists(os.path.join(self.root, "copied")))

    def test_parse_extra_item_windows_rejects_drive_destination(self):
        """R3P-4：盘符绝对目标按配置错误拒绝，错误信息指向目标而非源。"""
        source = write_text(os.path.join(self.tmp, "data.txt"), "x")
        config = self._config('[project]\nname= "demo"\n')
        with fake_host(True):
            with self.assertRaises(ConfigError) as caught:
                stager_module._parse_extra_item(
                    config, "data.txt:C:/Windows/Temp/escapeA.txt",
                    "package.files")
        message = str(caught.exception)
        self.assertIn("destination must be relative to the package root",
                      message)
        self.assertIn("C:/Windows/Temp/escapeA.txt", message)
        self.assertTrue(os.path.isfile(source))

    def test_parse_extra_item_windows_rejects_unc_destination(self):
        """R3P-4：UNC 绝对目标按配置错误拒绝，不再被静默改写成包内路径。"""
        write_text(os.path.join(self.tmp, "data.txt"), "x")
        config = self._config('[project]\nname= "demo"\n')
        with fake_host(True):
            with self.assertRaises(ConfigError) as caught:
                stager_module._parse_extra_item(
                    config, "data.txt:\\\\server\\share\\escapeB.txt",
                    "package.files")
        message = str(caught.exception)
        self.assertIn("destination must be relative to the package root",
                      message)

    def test_validate_extra_windows_rejects_absolute_destination(self):
        """R3P-4：--check-config 走的 validate_extra 与复制阶段同一结论。"""
        write_text(os.path.join(self.tmp, "data.txt"), "x")
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\nfiles= [%s]\n'
            % toml_quote("data.txt:C:/Windows/Temp/escapeA.txt"))
        with fake_host(True):
            with self.assertRaises(ConfigError) as caught:
                stager_module.validate_extra(config)
        self.assertIn("destination must be relative to the package root",
                      str(caught.exception))

    def test_parse_extra_item_windows_accepts_relative_destination(self):
        """R3P-4：相对包根的目标照常通过（Windows 分支）。"""
        write_text(os.path.join(self.tmp, "data.txt"), "x")
        config = self._config('[project]\nname= "demo"\n')
        with fake_host(True):
            source, destination = stager_module._parse_extra_item(
                config, "data.txt:etc/app.conf", "package.files")
        self.assertEqual("etc/app.conf", destination)
        self.assertTrue(os.path.isfile(source))

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_copy_extra_dirs_rejects_absolute_source_link(self):
        """R3P-2：package.dirs 源树里的绝对链接按配置错误拒绝，不复制宿主内容。"""
        source = os.path.join(self.tmp, "data")
        os.makedirs(source)
        write_text(os.path.join(source, "target.txt"), "payload\n")
        os.symlink("/etc/hostname", os.path.join(source, "abs_bad"))
        stager = self._stager()
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'dirs= [%s]\n' % toml_quote(source + ":share/data"))
        with self.assertRaises(ConfigError) as caught:
            stager.copy_extra(config)
        message = str(caught.exception)
        self.assertIn("absolute symbolic link", message)
        self.assertIn("self-contained", message)
        self.assertFalse(os.path.lexists(
            os.path.join(self.root, "share", "data", "abs_bad")))

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_validate_extra_rejects_absolute_source_link(self):
        """R3P-2：预检（--check-config）与复制阶段都拒绝源树绝对链接。"""
        source = os.path.join(self.tmp, "data")
        os.makedirs(source)
        os.symlink("/etc/hostname", os.path.join(source, "abs_bad"))
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'dirs= [%s]\n' % toml_quote(source + ":share/data"))
        with self.assertRaises(ConfigError):
            stager_module.validate_extra(config)

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_copy_extra_dirs_keeps_relative_links(self):
        """R3P-2：相对链接在 package.dirs 复制后仍是链接（与 usage.md 一致）。"""
        source = os.path.join(self.tmp, "data")
        os.makedirs(source)
        os.symlink("target.txt", os.path.join(source, "rel_link"))
        write_text(os.path.join(source, "target.txt"), "payload\n")
        stager = self._stager()
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\n'
            'dirs= [%s]\n' % toml_quote(source + ":share/data"))
        stager.copy_extra(config)
        copied = os.path.join(self.root, "share", "data", "rel_link")
        self.assertTrue(os.path.islink(copied))
        self.assertEqual("target.txt", os.readlink(copied))
        with open(copied, encoding="utf-8") as stream:
            self.assertEqual("payload\n", stream.read())

    def test_fix_rpath_is_noop_on_windows(self):
        """Windows 没有 RPATH，fix_rpath 直接返回。"""
        stager = self._stager(install_dir="")
        with fake_host(True):
            self.assertIsNone(stager.fix_rpath())

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_without_patchelf_and_no_bundled_elf_returns(self):
        """无自带动态库时缺 patchelf 只告警，不失败。"""
        app = write_elf(os.path.join(self.root, "opt", "demo", "demo"))
        stager = self._stager()
        stager.app_path = app
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("patchelf")
        self.assertIsNone(stager.fix_rpath())

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_bundled_elf_without_patchelf_raises(self):
        """自带动态库但缺 patchelf 是配置错误。"""
        app = write_elf(os.path.join(self.root, "opt", "demo", "demo"))
        write_elf(os.path.join(self.root, "opt", "demo", "lib",
                               "libfoo.so.1"))
        stager = self._stager()
        stager.app_path = app
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("patchelf")
        with self.assertRaises(ConfigError):
            stager.fix_rpath()

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_rewrites_dynamic_executable(self):
        """对动态可执行文件执行 patchelf --set-rpath（对外 argv 契约）。"""
        app = write_elf(os.path.join(self.root, "opt", "demo", "demo"))
        stager = self._stager()
        stager.app_path = app
        stager.fix_rpath()
        commands = self.chain.runner.commands()
        patchelf = [command for command in commands
                    if "--set-rpath" in command]
        self.assertTrue(patchelf)
        self.assertTrue(any(argument.startswith("$ORIGIN")
                            for argument in patchelf[0]))

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_static_executable_with_bundled_libs_raises(self):
        """静态主程序却自带库时包会坏，按 PackError 报出。"""
        app = write_elf(os.path.join(self.root, "opt", "demo", "demo"),
                        dynamic=False)
        write_elf(os.path.join(self.root, "opt", "demo", "lib",
                               "libfoo.so.1"))
        stager = self._stager()
        stager.app_path = app
        with self.assertRaises(PackError):
            stager.fix_rpath()

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_without_app_path_raises(self):
        """未定位可执行文件前调用 fix_rpath 是使用错误。"""
        with self.assertRaises(PackError):
            self._stager().fix_rpath()


    def test_init_windows_empty_install_dir_uses_staging_root(self):
        """Windows 上空/点号 install_dir 表示 staging 根目录。"""
        for value in ("", ".", "./"):
            with fake_host(True):
                stager = Stager(self.root, value, commands=self.chain.runner)
            self.assertEqual(self.root, stager.app_dir, value)

    def test_locate_app_reports_missing_when_only_other_executables(self):
        """staging 里只有名字不匹配的可执行文件时报 PackError。"""
        stager = self._stager("/opt/demo")
        other = write_binary(os.path.join(
            self.root, "usr", "bin", executable_name("other")))
        os.chmod(other, 0o755)
        with self.assertRaises(PackError):
            stager.locate_app(["demo"])

    def test_locate_app_rejects_unique_executable_with_other_name(self):
        """target 名字不匹配时不能静默打包另一个程序。"""
        stager = self._stager("/opt/demo")
        tool = write_binary(os.path.join(
            stager.app_dir, "bin", executable_name("other")))
        os.chmod(tool, 0o755)
        with self.assertRaises(PackError):
            stager.locate_app(["demo"])

    def test_fix_rpath_treats_plugin_elf_as_bundled_library(self):
        """插件目录里的 .so 被视为自带动态库。"""
        stager, app = self._stager_with_app()
        self.assertEqual(app, stager.locate_app(["demo"]))
        write_elf(os.path.join(stager.plugin_dir, "libhelper.so"))
        self.chain.bin.remove("patchelf")
        self._restrict_path_to_fake_bin()
        with fake_host(False):
            with self.assertRaises(ConfigError):
                stager.fix_rpath()


    def test_fix_rpath_warns_when_plugins_have_no_elf(self):
        """插件目录里没有 .so 时不视为自带库，只告警返回。"""
        stager, app = self._stager_with_app()
        self.assertEqual(app, stager.locate_app(["demo"]))
        write_text(os.path.join(stager.plugin_dir, "readme.txt"), "text\n")
        self.chain.bin.remove("patchelf")
        self._restrict_path_to_fake_bin()
        with fake_host(False):
            self.assertIsNone(stager.fix_rpath())

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_extra_dynamic_elf_without_patchelf_raises(self):
        """安装目录之外的额外动态 ELF 也需要 patchelf，不能静默跳过。"""
        stager, app = self._stager_with_app()
        self.assertEqual(app, stager.locate_app(["demo"]))
        extra = write_elf(os.path.join(self.root, "usr", "bin", "helper"))
        stager.extra_paths.append(extra)
        self.chain.bin.remove("patchelf")
        self._restrict_path_to_fake_bin()
        with fake_host(False):
            with self.assertRaises(ConfigError):
                stager.fix_rpath()

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_extra_static_elf_without_patchelf_returns(self):
        """静态 ELF 没有动态段，缺 patchelf 也不需要中断打包。"""
        stager, app = self._stager_with_app()
        self.assertEqual(app, stager.locate_app(["demo"]))
        extra = write_elf(os.path.join(self.root, "usr", "bin", "helper"),
                          dynamic=False)
        stager.extra_paths.append(extra)
        self.chain.bin.remove("patchelf")
        self._restrict_path_to_fake_bin()
        with fake_host(False):
            self.assertIsNone(stager.fix_rpath())

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_rewrites_non_executable_dynamic_elf_in_install_dir(self):
        """install_dir 内、lib/plugins 之外的 0644 动态 ELF 也要重写 RPATH。"""
        stager, app = self._stager_with_app()
        self.assertEqual(app, stager.locate_app(["demo"]))
        vendor = write_elf(os.path.join(stager.app_dir, "vendor", "lib",
                                        "libvendor.so"))
        os.chmod(vendor, 0o644)
        stager.fix_rpath()
        self.assertTrue(any(
            "--set-rpath" in command and command[-1] == vendor
            for command in self.chain.runner.commands()))

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_rewrites_non_executable_dynamic_elf_outside_install_dir(self):
        """install_dir 之外的 0644 动态 ELF（package.files）也重写 RPATH。"""
        stager, app = self._stager_with_app()
        self.assertEqual(app, stager.locate_app(["demo"]))
        helper = write_elf(os.path.join(self.root, "usr", "libexec", "tool"))
        os.chmod(helper, 0o644)
        stager.fix_rpath()
        self.assertTrue(any(
            "--set-rpath" in command and command[-1] == helper
            for command in self.chain.runner.commands()))

    @posix_only("平台不适用: Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_skips_static_non_executable_extra(self):
        """去掉可执行位过滤后，0644 静态 ELF 仍不会调用 patchelf。"""
        stager, app = self._stager_with_app()
        self.assertEqual(app, stager.locate_app(["demo"]))
        helper = write_elf(os.path.join(self.root, "usr", "libexec", "tool"),
                           dynamic=False)
        os.chmod(helper, 0o644)
        stager.fix_rpath()
        self.assertFalse(any(
            "--set-rpath" in command and command[-1] == helper
            for command in self.chain.runner.commands()))

    def test_copy_extra_rejects_source_containing_staging(self):
        """package.dirs 的源包含 staging（及 out_dir）时报 ConfigError。"""
        stager = self._stager()
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\ndirs= [%s]\n'
            % toml_quote(self.tmp + ":copied"))
        with self.assertRaises(ConfigError):
            stager.copy_extra(config)
        self.assertFalse(os.path.exists(os.path.join(self.root, "copied")))

    def test_copy_extra_rejects_source_equal_to_staging(self):
        """package.dirs 的源就是 staging 根目录时报 ConfigError。"""
        stager = self._stager()
        config = self._config(
            '[project]\nname= "demo"\n\n[package]\ndirs= [%s]\n'
            % toml_quote(self.root + ":copied"))
        with self.assertRaises(ConfigError):
            stager.copy_extra(config)
        self.assertFalse(os.path.exists(os.path.join(self.root, "copied")))


class TestStagerStaticPie(unittest.TestCase):
    """P-K2：静态 PIE 不能被 patchelf 改写（改写后产物运行段错误）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-stager-pie-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.root = os.path.join(self.tmp, "stage")
        self.stager = Stager(self.root, "/opt/demo",
                             commands=self.chain.runner)
        os.makedirs(self.stager.app_dir)

    def _static_pie_app(self):
        data = build_static_pie()
        path = write_elf_bytes(
            os.path.join(self.stager.app_dir, executable_name("demo")), data)
        self.stager.app_path = path
        return path, data

    @posix_only("Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_skips_static_pie_main(self):
        """静态 PIE 主程序跳过 patchelf，文件字节不变。"""
        app, data = self._static_pie_app()
        self.stager.fix_rpath()
        self.assertFalse([command for command in self.chain.runner.commands()
                          if "--set-rpath" in command])
        with open(app, "rb") as stream:
            self.assertEqual(data, stream.read())

    @posix_only("Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_static_pie_with_bundled_libs_raises(self):
        """静态 PIE 还带了动态库时包必坏，按 PackError 报出。"""
        self._static_pie_app()
        write_elf(os.path.join(self.stager.lib_dir, "libfoo.so.1"))
        with self.assertRaises(PackError):
            self.stager.fix_rpath()

    @posix_only("Windows 用 PE，无 RPATH/patchelf")
    def test_fix_rpath_skips_static_pie_extra_executable(self):
        """安装目录之外的静态 PIE 辅助程序也不被 patchelf 改写。"""
        self._static_pie_app()
        extra = write_elf_bytes(
            os.path.join(self.root, "usr", "libexec", "helper"),
            build_static_pie())
        self.stager.fix_rpath()
        self.assertFalse([command for command in self.chain.runner.commands()
                          if command[-1] == extra])


class TestStagerNormalizeLinks(unittest.TestCase):
    """P-K3：staging 绝对符号链接归一（相对化或拒绝）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-stager-links-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.root = os.path.join(self.tmp, "stage")
        self.install_dir = "/opt/demo"
        self.stager = Stager(self.root, self.install_dir,
                             commands=self.chain.runner)
        os.makedirs(self.stager.app_dir)
        self.share = os.path.join(self.stager.app_dir, "share")
        os.makedirs(self.share)

    def _link(self, name, target):
        path = os.path.join(self.share, name)
        os.symlink(target, path)
        return path

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_absolute_link_into_install_tree_becomes_relative(self):
        """指向目标机安装树内的绝对链接改写为等价相对链接。"""
        write_text(os.path.join(self.share, "real.txt"), "payload\n")
        link = self._link("abs_link", "/opt/demo/share/real.txt")
        self.stager.normalize_links()
        self.assertFalse(os.path.isabs(os.readlink(link)))
        self.assertEqual("real.txt", os.readlink(link))
        with open(link, encoding="utf-8") as stream:
            self.assertEqual("payload\n", stream.read())

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_absolute_link_to_install_root_becomes_relative(self):
        """指向安装目录根自身的绝对链接也是安装树内路径，应改写为相对链接。"""
        link = self._link("root_link", self.install_dir)
        self.stager.normalize_links()
        self.assertEqual("..", os.readlink(link))
        self.assertTrue(os.path.isdir(link))

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_directory_link_rebuilt_with_target_is_directory(self):
        """重建目录链接时标记 target_is_directory。

        Windows 上符号链接的文件/目录类型在创建时固定：目录链接不带
        ``target_is_directory`` 建出来是文件链接，解包后按目录访问会失败。
        """
        real_dir = os.path.join(self.share, "real_dir")
        os.makedirs(real_dir)
        link = self._link(
            "dir_link", os.path.join(self.install_dir, "share", "real_dir"))
        original = stager_module.os.symlink
        recorded = []

        def spy(source, destination, *args, **kwargs):
            recorded.append(kwargs.get("target_is_directory"))
            return original(source, destination, *args, **kwargs)

        with mock.patch.object(stager_module.os, "symlink", side_effect=spy):
            self.stager.normalize_links()
        self.assertEqual([True], recorded)
        self.assertTrue(os.path.isdir(link))

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_relative_link_is_kept(self):
        """相对链接原样保留。"""
        write_text(os.path.join(self.share, "real.txt"), "x")
        link = self._link("rel_link", "real.txt")
        self.stager.normalize_links()
        self.assertEqual("real.txt", os.readlink(link))

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_absolute_link_to_staged_build_path_becomes_relative(self):
        """指向 staging 内构建机真实路径的绝对链接改写为相对链接。"""
        real = write_text(os.path.join(self.share, "real.txt"), "x")
        link = self._link("build_link", os.path.abspath(real))
        self.stager.normalize_links()
        self.assertFalse(os.path.isabs(os.readlink(link)))
        self.assertTrue(os.path.isfile(link))

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_host_absolute_link_is_rejected(self):
        """安装树之外的主机绝对链接按 PackError 拒绝（不泄漏构建机路径）。"""
        outside = write_text(os.path.join(self.tmp, "outside.txt"), "host")
        self._link("host_link", os.path.abspath(outside))
        with self.assertRaises(PackError) as caught:
            self.stager.normalize_links()
        self.assertIn("absolute symbolic link", str(caught.exception))
        self.assertIn("self-contained", str(caught.exception))

    @posix_only("符号链接需要 POSIX 语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_dangling_absolute_link_is_rejected(self):
        """悬空绝对链接按 PackError 拒绝（各格式行为一致）。"""
        self._link("dangling", "/nonexistent/target/xyz")
        with self.assertRaises(PackError):
            self.stager.normalize_links()


if __name__ == "__main__":
    unittest.main()
