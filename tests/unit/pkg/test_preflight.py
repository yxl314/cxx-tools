# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.preflight`` 的单元测试：路径/工具预检与打包计划。"""

import contextlib
import io
import os
from pathlib import Path
import shutil
import tempfile
import unittest


from tests.support.pkg.binaries import default_install_dir, write_binary
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fake_host import fake_host, use_linux_host
from tests.support.pkg.elf import write_elf
from tests.support.pkg.fs import toml_quote, write_text

from cxx_tools.pkg import Config, ConfigError
from cxx_tools.pkg import preflight
from tests.support.pkg.platform import posix_only
from cxx_tools.common.log import set_quiet


class TestPreflight(unittest.TestCase):
    """validate / validate_paths / print_plan 的公开契约。"""

    def setUp(self):
        use_linux_host(self)
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-preflight-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        set_quiet(False)
        self.addCleanup(set_quiet, False)
        self.binary = write_binary(os.path.join(self.tmp, "app"))
        self.chain = use_fake_toolchain(self, self.tmp)

    def _config(self, text):
        """写一份配置并加载。"""
        path = write_text(os.path.join(self.tmp, "cxx_pkg.toml"), text)
        return Config(path)

    def _prebuilt(self, extra=""):
        """最小预编译配置。"""
        install_dir = default_install_dir()
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        return self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= ["tar.gz"]\n%s%s'
            % (toml_quote(self.binary), install_line, extra))

    def test_validate_paths_prebuilt_ok(self):
        """合法的预编译入口通过路径校验。"""
        preflight.validate_paths(self._prebuilt(), no_build=True)

    def test_validate_paths_prebuilt_missing_binary_raises(self):
        """no_build 但未配置 binary 是配置错误。"""
        config = self._config('[project]\nname= "demo"\n\n[build]\n'
                              'no_build= true\n')
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_prebuilt_shared_library_raises(self):
        """预编译入口是共享库（ET_DYN 且无 PT_INTERP）时按配置错误拒绝。"""
        binary = write_elf(os.path.join(self.tmp, "libdemo.so"))
        data = bytearray(Path(binary).read_bytes())
        data[16:18] = (3).to_bytes(2, "little")      # ET_DYN
        Path(binary).write_bytes(bytes(data))
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n' % toml_quote(binary))
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_prebuilt_non_elf_raises(self):
        """预编译入口不是 ELF 是配置错误。"""
        path = write_text(os.path.join(self.tmp, "script.sh"),
                          "#!/bin/sh\nexit 0\n")
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n' % toml_quote(path))
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_build_source_missing_raises(self):
        """构建模式源码目录不存在是配置错误。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "missing-dir"\n')
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=False)

    def test_validate_paths_build_system_ambiguous_raises(self):
        """构建系统不明确是配置错误。"""
        write_text(os.path.join(self.tmp, "CMakeLists.txt"), "")
        write_text(os.path.join(self.tmp, "app.pro"), "")
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "auto"\n')
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=False)

    def test_validate_paths_cmake_missing_entry_raises(self):
        """显式 cmake 但缺少 CMakeLists.txt 是配置错误。"""
        os.makedirs(os.path.join(self.tmp, "project"))
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\n')
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=False)

    def test_validate_paths_extra_destination_escape_raises(self):
        """额外文件目标含 .. 是配置错误（与复制阶段同一结论）。"""
        data = os.path.join(self.tmp, "data")
        os.makedirs(data)
        write_text(os.path.join(data, "payload.txt"), "payload\n")
        config = self._prebuilt(
            'files= [%s]\n' % toml_quote(data + ":../outside"))
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_out_dir_is_file_raises(self):
        """out_dir 指向普通文件是配置错误。"""
        out = os.path.join(self.tmp, "dist")
        write_text(out, "not a directory\n")
        config = self._prebuilt('out_dir= "dist"\n')
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_rejects_cross_enabled_on_windows(self):
        """Windows 不支持交叉编译，启用 [cross] 必须报配置错误。"""
        config = self._prebuilt('\n[cross]\nenabled= true\n')
        with fake_host(True):
            with self.assertRaises(ConfigError):
                preflight.validate_paths(config, no_build=True)

    def test_validate_paths_cross_toolchain_missing_raises(self):
        """交叉模式配置的 toolchain 不存在是配置错误。"""
        with self.assertRaises(ConfigError):
            config = self._prebuilt(
                '\n[cross]\nenabled= true\n'
                'toolchain= "/definitely/missing.cmake"\n')
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_qt_disabled_skips_qt_paths(self):
        """[qt].enabled=false 时不再校验 Qt 路径。"""
        config = self._prebuilt(
            '\n[qt]\nenabled= false\nprefix= "missing-prefix"\n'
            'plugins= "missing-plugins"\n')
        preflight.validate_paths(config, no_build=True)

    def test_validate_paths_qt_prefix_missing_raises(self):
        """配置的 Qt 前缀不存在是配置错误。"""
        config = self._prebuilt('\n[qt]\nprefix= "/definitely/missing-qt"\n')
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_windows_qmldir_missing_raises(self):
        """Windows 上 [qt] qmldir 指向不存在的目录是配置错误。"""
        with fake_host(True):
            binary = write_binary(os.path.join(self.tmp, "app.exe"))
            config = self._config(
                '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
                'binary= %s\n\n[qt]\nqmldir= "/definitely/missing-qml"\n'
                % toml_quote(binary))
            with self.assertRaises(ConfigError) as caught:
                preflight.validate_paths(config, no_build=True)
        self.assertIn("qmldir", str(caught.exception))

    def test_validate_paths_windows_qmldir_existing_passes(self):
        """Windows 上已存在的 qmldir 目录通过路径校验。"""
        with fake_host(True):
            binary = write_binary(os.path.join(self.tmp, "app.exe"))
            qml = os.path.join(self.tmp, "qml")
            os.makedirs(qml)
            config = self._config(
                '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
                'binary= %s\n\n[qt]\nqmldir= %s\n'
                % (toml_quote(binary), toml_quote(qml)))
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_posix_ignores_qmldir(self):
        """POSIX 上 qmldir 不生效，不做存在性校验（配置可跨平台复用）。"""
        with fake_host(False):
            binary = write_binary(os.path.join(self.tmp, "app"))
            config = self._config(
                '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
                'binary= %s\n\n[qt]\nqmldir= "/definitely/missing-qml"\n'
                % toml_quote(binary))
            preflight.validate_paths(config, no_build=True)

    def _build_source_config(self, extra=""):
        """建最小 CMake 源码目录并返回构建模式配置。

        Args:
            extra (str): 追加在 [build] 段后的字段文本。

        Returns:
            Config: 已加载的配置。
        """
        source = os.path.join(self.tmp, "project")
        if not os.path.isdir(source):
            os.makedirs(source)
        write_text(os.path.join(source, "CMakeLists.txt"), "")
        return self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\n%s' % extra)

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，模拟工具确实缺失的环境。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_missing_readelf_raises(self):
        """缺 readelf 时按工具缺失报 ConfigError。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("readelf")
        with self.assertRaises(ConfigError):
            preflight.validate(self._prebuilt(), ["tar.gz"], no_build=True, commands=self.chain.runner)

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_missing_ldd_raises(self):
        """缺 ldd 时按工具缺失报 ConfigError。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("ldd")
        with self.assertRaises(ConfigError):
            preflight.validate(self._prebuilt(), ["tar.gz"], no_build=True, commands=self.chain.runner)

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_missing_patchelf_raises(self):
        """预编译入口带非系统依赖且缺 patchelf 时报 ConfigError。"""
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: [libfoo.so.1]\n")
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("patchelf")
        with self.assertRaises(ConfigError):
            preflight.validate(self._prebuilt(), ["tar.gz"], no_build=True, commands=self.chain.runner)

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_rpm_needs_rpmbuild(self):
        """请求 rpm 格式但缺 rpmbuild 时报 ConfigError。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("rpmbuild")
        with self.assertRaises(ConfigError):
            preflight.validate(self._prebuilt(), ["rpm"], no_build=True, commands=self.chain.runner)

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_deb_needs_dpkg_deb(self):
        """请求 deb 格式但缺 dpkg-deb 时报 ConfigError。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("dpkg-deb")
        with self.assertRaises(ConfigError):
            preflight.validate(self._prebuilt(), ["deb"], no_build=True, commands=self.chain.runner)

    def _static_prebuilt(self, arch=True):
        """静态链接预编译入口的配置；arch=False 时不配置显式架构。"""
        binary = write_binary(os.path.join(self.tmp, "static"),
                              dynamic=False)
        arch_line = 'arch= "x86_64"\n' if arch else ""
        return self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= ["tar.gz"]\n%s'
            % (toml_quote(binary), arch_line))

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_static_prebuilt_skips_dynamic_tools(self):
        """静态预编译入口不需要 readelf/ldd/patchelf（已配置架构）。"""
        self._restrict_path_to_fake_bin()
        for name in ("readelf", "ldd", "patchelf"):
            self.chain.bin.remove(name)
        preflight.validate(self._static_prebuilt(), ["tar.gz"], no_build=True, commands=self.chain.runner)

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_static_prebuilt_needs_readelf_for_arch(self):
        """静态入口未配置架构时仍需 readelf 识别架构，报可操作错误。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("readelf")
        with self.assertRaises(ConfigError) as caught:
            preflight.validate(self._static_prebuilt(arch=False),
                               ["tar.gz"], no_build=True, commands=self.chain.runner)
        self.assertIn("[package] arch", str(caught.exception))

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_build_mode_missing_dynamic_tools_warns(self):
        """构建模式产物未生成：缺 readelf/ldd/patchelf 只警告，不硬失败。"""
        config = self._build_source_config('\n[package]\narch= "x86_64"\n')
        self._restrict_path_to_fake_bin()
        for name in ("readelf", "ldd", "patchelf"):
            self.chain.bin.remove(name)
        preflight.validate(config, ["tar.gz"], no_build=False, commands=self.chain.runner)
        warnings = " ".join(self.chain.warnings)
        self.assertIn("readelf", warnings)
        self.assertIn("ldd", warnings)
        self.assertIn("patchelf", warnings)
        self.assertIn("build-mode preflight", warnings)

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_build_mode_needs_readelf_without_arch(self):
        """构建模式未配置架构时 readelf 是硬需求，不能等打包阶段才失败。"""
        config = self._build_source_config()
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("readelf")
        with self.assertRaises(ConfigError) as caught:
            preflight.validate(config, ["tar.gz"], no_build=False, commands=self.chain.runner)
        self.assertIn("[package] arch", str(caught.exception))

    @posix_only("Windows 不需要 readelf/ldd/patchelf，且 deb/rpm 在 Windows 被拒绝")
    def test_validate_tools_build_mode_still_requires_cmake(self):
        """构建模式放宽的是 ELF 依赖工具，构建工具缺失仍然硬失败。"""
        config = self._build_source_config()
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("cmake")
        with self.assertRaises(ConfigError):
            preflight.validate(config, ["tar.gz"], no_build=False, commands=self.chain.runner)

    def test_validate_tools_all_present_passes(self):
        """工具齐备时预检通过，不创建任何文件。"""
        config = self._prebuilt()
        preflight.validate(config, ["tar.gz"], no_build=True, commands=self.chain.runner)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_print_plan_creates_no_files(self):
        """计划只输出，不创建 dist 或工作目录。"""
        config = self._prebuilt()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIsNone(preflight.print_plan(
                config, ["tar.gz"], True, 4, "/opt/demo", commands=self.chain.runner))
        self.assertNotEqual("", output.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_print_plan_rejects_undetectable_build_system(self):
        """自动识别不出构建系统时计划阶段报配置错误。"""
        config = self._config('[project]\nname= "demo"\n')
        with self.assertRaises(ConfigError):
            preflight.print_plan(config, ["tar.gz"], False, 4, "/opt/demo", commands=self.chain.runner)


    def test_print_plan_build_mode_omits_prebuilt_binary(self):
        """构建模式（no_build=False）只打印构建计划。"""
        config = self._build_source_config()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIsNone(preflight.print_plan(
                config, ["tar.gz"], False, 2, "", commands=self.chain.runner))
        self.assertNotEqual("", output.getvalue())

    def test_print_plan_windows_reports_dll_dependencies(self):
        """Windows 计划分支打印 PE 依赖、windeployqt 与 DLL 搜索目录。"""
        config = self._prebuilt()
        output = io.StringIO()
        with fake_host(True):
            with contextlib.redirect_stdout(output):
                self.assertIsNone(preflight.print_plan(
                    config, ["zip"], True, 1, "", commands=self.chain.runner))
        self.assertNotEqual("", output.getvalue())

    def test_validate_paths_rejects_invalid_install_mode(self):
        """[build] install 取值非法时加载期直接报配置错误。"""
        with self.assertRaises(ConfigError):
            self._config(
                '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
                'binary= %s\ninstall= "maybe"\n' % toml_quote(self.binary))

    def test_validate_paths_rejects_relative_install_prefix(self):
        """[build] install_prefix 必须是绝对路径。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\ninstall_prefix= "stage"\n'
            % toml_quote(self.binary))
        with self.assertRaises(ConfigError):
            preflight.validate_paths(config, no_build=True)

    def test_validate_paths_windows_override_points_to_install_prefix(self):
        """Windows 上 cmake_args 覆盖前缀时，错误信息指向 install_prefix。"""
        # fake_host() 只改平台判定，不改变 fixture 的生成方式；必须在假
        # Windows 环境内生成 PE，否则 Linux 上会先被 ELF/PE 格式检查拦下，
        # 到不了本用例要验证的 install_prefix 提示。
        with fake_host(True):
            binary = write_binary(os.path.join(self.tmp, "app.exe"))
            config = self._config(
                '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
                'binary= %s\ncmake_args= "-DCMAKE_INSTALL_PREFIX=/opt/x"\n'
                % toml_quote(binary))
            with self.assertRaises(ConfigError) as caught:
                preflight.validate_paths(config, no_build=True)
        self.assertIn("install_prefix", str(caught.exception))

    def test_print_plan_build_mode_reports_install_settings(self):
        """构建计划打印 install 策略与安装前缀。"""
        config = self._build_source_config(
            'install= false\ninstall_prefix= "/opt/stage"\n')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            preflight.print_plan(config, ["tar.gz"], False, 2, "", commands=self.chain.runner)
        text = output.getvalue()
        self.assertIn("plan install=false", text)
        self.assertIn("/opt/stage", text)

    def test_print_plan_no_build_omits_install_settings(self):
        """预编译入口没有安装阶段，计划不打印 install 行。"""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            preflight.print_plan(self._prebuilt(), ["tar.gz"], True, 1, "", commands=self.chain.runner)
        self.assertNotIn("plan install=", output.getvalue())

    def test_print_plan_normalizes_explicit_arch_aliases(self):
        """计划里的包名用归一化架构：x86_64 → deb 的 amd64。"""
        config = self._prebuilt('arch= "x86_64"\n')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            preflight.print_plan(config, ["tar.gz", "deb"], True, 1, "",
                                 commands=self.chain.runner)
        text = output.getvalue()
        self.assertIn("demo-1.0.0-x86_64.tar.gz", text)
        self.assertIn("demo_1.0.0_amd64.deb", text)
        self.assertNotIn("demo_1.0.0_x86_64.deb", text)

    def test_print_plan_normalizes_arm64_alias_for_tar(self):
        """计划里的包名用归一化架构：arm64 → tar 的 aarch64。"""
        config = self._prebuilt('arch= "arm64"\n')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            preflight.print_plan(config, ["tar.gz", "deb"], True, 1, "",
                                 commands=self.chain.runner)
        text = output.getvalue()
        self.assertIn("demo-1.0.0-aarch64.tar.gz", text)
        self.assertNotIn("demo-1.0.0-arm64.tar.gz", text)
        self.assertIn("demo_1.0.0_arm64.deb", text)


if __name__ == "__main__":
    unittest.main()
