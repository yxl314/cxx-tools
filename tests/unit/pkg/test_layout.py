# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.layout`` 的单元测试：命名、架构与外部工具识别。"""

import os
import shutil
import tempfile
import unittest
from unittest import mock


from tests.support.pkg.fake_bin import write_fake_executable
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import toml_quote, write_text
from tests.support.pkg.pe import write_pe

from cxx_tools.pkg import Config, ConfigError, PackError
from cxx_tools.common import host
from cxx_tools.pkg import layout


class TestLayout(unittest.TestCase):
    """纯计算与工具识别规则；外部工具一律用替身。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-layout-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(
            self, self.tmp,
            tools=("cmake", "qmake", "make", "windeployqt", "readelf"))

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，用于模拟工具缺失。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    def _config(self, text):
        """写一份配置并加载。"""
        path = write_text(os.path.join(self.tmp, "cxx_pkg.toml"),
                          '[project]\nname= "demo"\n' + text)
        return Config(path)

    def test_package_name_formats_use_arch_slots(self):
        """tar/deb/rpm 三种格式分别取 arch 元组的三个位置。"""
        arch = ("x86_64", "amd64", "x86_64")
        self.assertEqual("demo-1.0.0-x86_64.tar.gz",
                         layout.package_name("tar.gz", "demo", "1.0.0", arch))
        self.assertEqual("demo_1.0.0_amd64.deb",
                         layout.package_name("deb", "demo", "1.0.0", arch))
        self.assertEqual("demo-1.0.0-1.x86_64.rpm",
                         layout.package_name("rpm", "demo", "1.0.0", arch))

    def test_package_names_follow_requested_order(self):
        """package_names 按格式请求顺序返回文件名。"""
        config = self._config("")
        names = layout.package_names(
            config, ("a", "b", "c"), ["rpm", "tar.gz"])
        self.assertEqual(["demo-1.0.0-1.c.rpm", "demo-1.0.0-a.tar.gz"],
                         names)

    def test_detect_system_explicit_value_wins(self):
        """显式配置的构建系统直接返回。"""
        config = self._config('[build]\nsystem= "cmake"\n')
        self.assertEqual("cmake", layout.detect_system(config))

    def test_detect_system_unsupported_value_raises(self):
        """不支持的构建系统名是配置错误。"""
        config = self._config('[build]\nsystem= "meson"\n')
        with self.assertRaises(ConfigError):
            layout.detect_system(config)

    def test_detect_system_auto_finds_cmake(self):
        """auto 模式通过 CMakeLists.txt 识别 cmake。"""
        write_text(os.path.join(self.tmp, "CMakeLists.txt"), "")
        config = self._config('[build]\nsystem= "auto"\n')
        self.assertEqual("cmake", layout.detect_system(config))

    def test_detect_system_auto_finds_qmake(self):
        """auto 模式通过唯一 .pro 识别 qmake。"""
        write_text(os.path.join(self.tmp, "app.pro"), "")
        config = self._config('[build]\nsystem= "auto"\n')
        self.assertEqual("qmake", layout.detect_system(config))

    def test_detect_system_auto_rejects_ambiguous_entries(self):
        """两种入口同时存在时报配置错误，而不是静默选择。"""
        write_text(os.path.join(self.tmp, "CMakeLists.txt"), "")
        write_text(os.path.join(self.tmp, "app.pro"), "")
        config = self._config('[build]\nsystem= "auto"\n')
        with self.assertRaises(ConfigError):
            layout.detect_system(config)

    def test_detect_system_auto_without_entry_raises(self):
        """没有可识别入口时报配置错误。"""
        config = self._config('[build]\nsystem= "auto"\n')
        with self.assertRaises(ConfigError):
            layout.detect_system(config)

    def test_find_qmake_uses_qt_prefix_bin(self):
        """未显式配置时按 [qt] prefix/bin/qmake 查找。"""
        prefix = os.path.join(self.tmp, "qt")
        os.makedirs(os.path.join(prefix, "bin"))
        qmake = os.path.join(prefix, "bin", "qmake")
        write_text(qmake, "#!/bin/sh\nexit 0\n")
        os.chmod(qmake, 0o755)
        config = self._config('[qt]\nprefix= "qt"\n')
        self.assertEqual(qmake, layout.find_qmake(config))

    def test_find_qmake_explicit_path_is_used(self):
        """显式配置的 qmake 优先于 PATH。"""
        explicit = self.chain.bin.tool_path("qmake")
        config = self._config(
            '[build]\nqmake= %s\n' % toml_quote(explicit))
        self.assertEqual(self.chain.bin.tool_path("qmake"),
                         layout.find_qmake(config))

    def test_find_qmake_uses_platform_default_candidate(self):
        """PATH 缺省按平台候选探测，而不是硬编码 qmake。"""
        config = self._config("")
        with mock.patch.object(layout.host, "default_qmake",
                               return_value="qmake6"), \
             mock.patch.object(layout.shutil, "which",
                               return_value="/qt/bin/qmake6") as which:
            self.assertEqual("/qt/bin/qmake6", layout.find_qmake(config))
        which.assert_called_once_with("qmake6")

    def test_find_qmake_missing_returns_empty(self):
        """完全找不到 qmake 时返回空字符串，由调用方报错。"""
        empty = os.path.join(self.tmp, "empty-bin")
        os.makedirs(empty)
        old_path = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = empty
        config = self._config('[qt]\nprefix= "/definitely/missing"\n')
        self.assertEqual("", layout.find_qmake(config))

    def test_find_make_default_and_explicit(self):
        """make 缺省走平台候选，显式配置优先。"""
        self.assertEqual(host.default_make(),
                         layout.find_make(self._config("")))
        config = self._config("")
        with mock.patch.object(layout.host, "default_make",
                               return_value="mingw32-make"):
            self.assertEqual("mingw32-make", layout.find_make(config))
        self.assertEqual("gmake",
                         layout.find_make(self._config(
                             '[build]\nmake= "gmake"\n')))

    def test_find_make_literal_make_maps_to_platform_default_on_windows(self):
        """R3C-4：显式``make``在 Windows 上与 audit/standardize 同样映射。"""
        config = self._config('[build]\nmake= "make"\n')
        with mock.patch.object(layout.host, "is_windows", return_value=True), \
                mock.patch.object(layout.host, "default_make",
                                  return_value="mingw32-make"):
            self.assertEqual("mingw32-make", layout.find_make(config))
        with mock.patch.object(layout.host, "is_windows", return_value=False):
            self.assertEqual("make", layout.find_make(config))

    def test_find_cmake_empty_value_falls_back_to_path(self):
        """显式空值按未设置处理，回退 PATH 中的 cmake。"""
        config = self._config('[build]\ncmake= ""\n')
        self.assertEqual(self.chain.bin.tool_path("cmake"),
                         layout.find_cmake(config))

    def test_find_cmake_missing_returns_command_name(self):
        """PATH 中没有 cmake 时返回命令名，由调用方判定工具缺失。"""
        config = self._config('[build]\ncmake= "definitely-missing-cmake"\n')
        self.assertEqual("definitely-missing-cmake",
                         layout.find_cmake(config))

    def test_config_lib_dirs_resolves_relative_entries(self):
        """lib_dirs 的相对项按配置文件目录解析，绝对项原样保留。"""
        config = self._config(
            '[build]\nlib_dirs= ["libs", "/opt/system-libs"]\n')
        self.assertEqual(
            [os.path.join(self.tmp, "libs"),
             os.path.abspath("/opt/system-libs")],
            layout.config_lib_dirs(config, "build"))

    def test_find_windeployqt_uses_qt_prefix_bin_for_windows_exe(self):
        """prefix/bin 里的 windeployqt.exe 候选被优先识别。"""
        prefix = os.path.join(self.tmp, "qt")
        os.makedirs(os.path.join(prefix, "bin"))
        exe = os.path.join(prefix, "bin", "windeployqt.exe")
        write_text(exe, "placeholder\n")
        config = self._config('[qt]\nprefix= "qt"\n')
        self.assertEqual(exe, layout.find_windeployqt(config, commands=self.chain.runner))

    def test_find_windeployqt_missing_returns_empty(self):
        """找不到 windeployqt 时返回空字符串。"""
        config = self._config('[qt]\nwindeployqt= "/definitely/missing"\n')
        self.assertEqual("", layout.find_windeployqt(config, commands=self.chain.runner))

    def test_cmake_install_prefix_override_detects_joined_form(self):
        """-DCMAKE_INSTALL_PREFIX=... 连写形式被识别。"""
        config = self._config(
            '[build]\ncmake_args= "-DFOO=1 -DCMAKE_INSTALL_PREFIX=/opt/x"\n')
        self.assertEqual("-DCMAKE_INSTALL_PREFIX=/opt/x",
                         layout.cmake_install_prefix_override(config))

    def test_cmake_install_prefix_override_detects_split_form(self):
        """-D CMAKE_INSTALL_PREFIX=... 形式同样被识别。"""
        config = self._config(
            '[build]\ncmake_args= "-D CMAKE_INSTALL_PREFIX=/opt/x"\n')
        self.assertEqual("CMAKE_INSTALL_PREFIX=/opt/x",
                         layout.cmake_install_prefix_override(config))

    def test_cmake_install_prefix_override_keeps_windows_backslashes(self):
        """Windows 反斜杠路径不被参数拆分吞掉，连写/分体形式都能识别。"""
        joined = self._config(
            '[build]\ncmake_args= %s\n'
            % toml_quote(r"-DCMAKE_INSTALL_PREFIX=C:\stage\demo"))
        split = self._config(
            '[build]\ncmake_args= %s\n'
            % toml_quote(r'-D CMAKE_INSTALL_PREFIX="C:\Program Files\demo"'))
        with fake_host(True):
            self.assertEqual(
                r"-DCMAKE_INSTALL_PREFIX=C:\stage\demo",
                layout.cmake_install_prefix_override(joined))
            self.assertEqual(
                r"CMAKE_INSTALL_PREFIX=C:\Program Files\demo",
                layout.cmake_install_prefix_override(split))

    def test_cmake_install_prefix_override_absent_returns_empty(self):
        """未覆盖安装前缀时返回空字符串。"""
        config = self._config('[build]\ncmake_args= "-DFOO=1"\n')
        self.assertEqual("", layout.cmake_install_prefix_override(config))

    def test_readelf_command_native_uses_path_default(self):
        """native 模式忽略 [cross] readelf，使用 PATH 中的 readelf。"""
        config = self._config(
            '[cross]\nreadelf= "/opt/target/readelf"\n')
        self.assertEqual("readelf", layout.readelf_command(config))

    def test_readelf_command_cross_uses_configured_tool(self):
        """cross 模式使用 [cross] readelf。"""
        config = self._config(
            '[cross]\nenabled= true\nreadelf= "/opt/target/readelf"\n')
        self.assertEqual("/opt/target/readelf", layout.readelf_command(config))

    def test_qmake_project_file_uses_configured_path(self):
        """[build] project_file 指定入口时直接使用。"""
        pro = write_text(os.path.join(self.tmp, "app.pro"),
                         "SOURCES += main.cpp\n")
        config = self._config('[build]\nproject_file= "app.pro"\n')
        self.assertEqual(pro, layout.qmake_project_file(config, self.tmp))

    def test_qmake_project_file_auto_selects_single_pro(self):
        """自动查找时唯一的 .pro 被选中。"""
        pro = write_text(os.path.join(self.tmp, "only.pro"), "\n")
        self.assertEqual(pro, layout.qmake_project_file(self._config(""),
                                                        self.tmp))

    def test_qmake_project_file_rejects_missing_entry(self):
        """.pro 缺失属于配置错误。"""
        with self.assertRaises(ConfigError):
            layout.qmake_project_file(self._config(""), self.tmp)

    def test_qmake_project_file_rejects_multiple_entries(self):
        """多个 .pro 且未指定 project_file 时属于配置错误。"""
        write_text(os.path.join(self.tmp, "a.pro"), "\n")
        write_text(os.path.join(self.tmp, "b.pro"), "\n")
        with self.assertRaises(ConfigError):
            layout.qmake_project_file(self._config(""), self.tmp)

    def test_configured_arch_package_value_wins(self):
        """[package] arch 优先于 [cross] arch。"""
        config = self._config(
            '[package]\narch= "arm64"\n\n[cross]\n'
            'enabled= true\narch= "armhf"\n')
        self.assertEqual("arm64", layout.configured_arch(config))

    def test_configured_arch_cross_value_needs_cross_enabled(self):
        """[cross] arch 只在交叉模式启用时生效。"""
        config = self._config('[cross]\narch= "armhf"\n')
        self.assertIsNone(layout.configured_arch(config))
        enabled = self._config(
            '[cross]\nenabled= true\narch= "armhf"\n')
        with mock.patch("cxx_tools.pkg.layout.host.is_windows",
                        return_value=False):
            self.assertEqual("armhf", layout.configured_arch(enabled))

    def test_configured_arch_uses_cross_value_when_enabled(self):
        """启用 [cross] 时使用其 arch。"""
        config = self._config(
            '[cross]\nenabled= true\narch= "armhf"\n')
        self.assertEqual("armhf", layout.configured_arch(config))

    def test_detect_arch_explicit_override_skips_detection(self):
        """显式架构不调用 readelf。"""
        config = self._config('[package]\narch= "riscv64"\n')
        self.assertEqual(("riscv64", "riscv64", "riscv64"),
                         layout.detect_arch(config, "ignored", commands=self.chain.runner))

    def test_detect_arch_maps_explicit_aliases_per_format(self):
        """显式 x86_64/armhf 要落成各格式自己的架构名（Linux 三元组口径）。"""
        config = self._config('[package]\narch= "x86_64"\n')
        with fake_host(False):
            self.assertEqual(("x86_64", "amd64", "x86_64"),
                             layout.detect_arch(config, "ignored", commands=self.chain.runner))
        config = self._config('[package]\narch= "armhf"\n')
        with fake_host(False):
            self.assertEqual(("armv7l", "armhf", "armv7hl"),
                             layout.detect_arch(config, "ignored", commands=self.chain.runner))

    def test_detect_arch_explicit_arch_on_macos_keeps_macho_names(self):
        """S4：macOS 上显式 arm64/aarch64 都归一到 Mach-O 的 ``arm64``。

        Linux 三元组把 arm64 展开成 tar 的 ``aarch64``，与 macOS 自动探测的
        ``arm64`` 分叉：同一台机器上显式 arch / 自动探测 / --dry-run 会给出
        不同包名。
        """
        for value in ("arm64", "aarch64"):
            config = self._config(
                '[package]\narch= %s\n' % toml_quote(value))
            with fake_host(macos=True):
                self.assertEqual(
                    ("arm64", "arm64", "arm64"),
                    layout.detect_arch(config, "ignored",
                                       commands=self.chain.runner))
                self.assertEqual(("arm64", "arm64", "arm64"),
                                 layout.planned_arch(config))

    def test_detect_arch_explicit_x86_64_on_macos_keeps_macho_name(self):
        """macOS 上显式 amd64/x86_64 统一为 Mach-O 的 ``x86_64``。"""
        for value in ("x86_64", "amd64"):
            config = self._config(
                '[package]\narch= %s\n' % toml_quote(value))
            with fake_host(macos=True):
                self.assertEqual(
                    ("x86_64", "x86_64", "x86_64"),
                    layout.detect_arch(config, "ignored",
                                       commands=self.chain.runner))

    def test_planned_arch_normalizes_explicit_aliases(self):
        """--dry-run 计划的三元组与 detect_arch 的显式架构归一化一致。"""
        config = self._config('[package]\narch= "x86_64"\n')
        with fake_host(False):
            self.assertEqual(("x86_64", "amd64", "x86_64"),
                             layout.planned_arch(config))
        config = self._config('[package]\narch= "arm64"\n')
        with fake_host(False):
            self.assertEqual(("aarch64", "arm64", "aarch64"),
                             layout.planned_arch(config))

    def test_planned_arch_without_override_uses_placeholder(self):
        """未配置显式架构时计划只能用占位符（真实架构打包时才探测）。"""
        self.assertEqual(("<target-arch>", "<target-arch>", "<target-arch>"),
                         layout.planned_arch(self._config("")))

    def test_planned_arch_uses_cross_arch_when_enabled(self):
        """启用交叉编译时计划使用 [cross].arch 并同样归一化（Linux 口径）。"""
        config = self._config(
            '[cross]\nenabled= true\narch= "armhf"\n')
        with fake_host(False):
            self.assertEqual(("armv7l", "armhf", "armv7hl"),
                             layout.planned_arch(config))

    def test_detect_arch_uses_readelf_machine_on_posix(self):
        """POSIX 上按 readelf Machine 映射三套架构名。"""
        self.chain.runner.machine = "AArch64"
        config = self._config("")
        with fake_host(False):
            self.assertEqual(("aarch64", "arm64", "aarch64"),
                             layout.detect_arch(config, "app", commands=self.chain.runner))

    def test_detect_arch_unknown_machine_raises(self):
        """readelf 输出无法识别时报 PackError，提示配置显式架构。"""
        self.chain.runner.machine = "Some Future CPU"
        config = self._config("")
        with fake_host(False):
            with self.assertRaises(PackError):
                layout.detect_arch(config, "app", commands=self.chain.runner)

    def test_detect_arch_missing_readelf_raises_config_error(self):
        """缺 readelf 且未配置显式架构时报可操作的配置错误。"""
        old_path = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir
        self.chain.bin.remove("readelf")
        with fake_host(False):
            with self.assertRaises(ConfigError) as caught:
                layout.detect_arch(self._config(""), "app", commands=self.chain.runner)
        self.assertIn("readelf", str(caught.exception))
        self.assertIn("[package] arch", str(caught.exception))

    def test_detect_arch_uses_pe_machine_on_windows(self):
        """Windows 上按 PE Machine 字段返回 win64。"""
        app = write_pe(os.path.join(self.tmp, "app.exe"), [])
        config = self._config("")
        with fake_host(True):
            self.assertEqual(("win64", "win64", "win64"),
                             layout.detect_arch(config, app, commands=self.chain.runner))


    def test_find_windeployqt_prefers_explicit_name_on_path(self):
        """显式配置的是 PATH 上的命令名时返回 which 结果。"""
        config = self._config('[qt]\nwindeployqt= "windeployqt"\n')
        self.assertEqual(
            os.path.normcase(self.chain.bin.tool_path("windeployqt")),
            os.path.normcase(layout.find_windeployqt(config, commands=self.chain.runner)))

    def test_find_windeployqt_uses_qt_prefix_bin(self):
        """prefix/bin 里有候选时直接返回，不再查 PATH。"""
        prefix = os.path.join(self.tmp, "qt")
        os.makedirs(os.path.join(prefix, "bin"))
        candidate = write_fake_executable(
            os.path.join(prefix, "bin", "windeployqt"))
        config = self._config('[qt]\nprefix= %s\n' % toml_quote(prefix))
        self.assertEqual(candidate, layout.find_windeployqt(config, commands=self.chain.runner))

    def test_find_windeployqt_uses_qmake_query_bindir(self):
        """prefix 为空时用 qmake -query 的 QT_INSTALL_BINS 找候选。"""
        bindir = os.path.join(self.tmp, "qbindir")
        os.makedirs(bindir)
        candidate = write_fake_executable(
            os.path.join(bindir, "windeployqt"))
        self.chain.runner.expect(lambda call: "-query" in call.command,
                                 output=bindir + "\n")
        config = self._config("")
        self.assertEqual(candidate, layout.find_windeployqt(config, commands=self.chain.runner))

    def test_find_windeployqt_falls_back_to_path_when_bindir_empty(self):
        """qmake 查到的 bindir 没有候选时回退到 PATH。"""
        bindir = os.path.join(self.tmp, "emptybindir")
        os.makedirs(bindir)
        self.chain.runner.expect(lambda call: "-query" in call.command,
                                 output=bindir + "\n")
        config = self._config("")
        self.assertEqual(
            os.path.normcase(self.chain.bin.tool_path("windeployqt")),
            os.path.normcase(layout.find_windeployqt(config, commands=self.chain.runner)))

    def test_find_windeployqt_skips_query_without_qmake(self):
        """qmake 不可用时跳过 query，直接按 PATH 查找。"""
        self.chain.bin.remove("qmake")
        self._restrict_path_to_fake_bin()
        config = self._config("")
        self.assertEqual(
            os.path.normcase(self.chain.bin.tool_path("windeployqt")),
            os.path.normcase(layout.find_windeployqt(config, commands=self.chain.runner)))

    def test_find_windeployqt_returns_empty_when_absent_everywhere(self):
        """所有来源都没有候选时返回空字符串。"""
        self.chain.bin.remove("windeployqt")
        self.chain.bin.remove("qmake")
        self._restrict_path_to_fake_bin()
        config = self._config("")
        self.assertEqual("", layout.find_windeployqt(config, commands=self.chain.runner))

    def test_qmake_project_file_accepts_absolute_existing_path(self):
        """project_file 是绝对路径时直接校验存在性并返回。"""
        project = write_text(os.path.join(self.tmp, "custom.pro"), "")
        config = self._config(
            '[build]\nsystem= "qmake"\nproject_file= %s\n'
            % toml_quote(project))
        self.assertEqual(project, layout.qmake_project_file(config, self.tmp))

    def test_qmake_project_file_missing_configured_file_raises(self):
        """配置的 project_file 不存在时抛 ConfigError。"""
        config = self._config(
            '[build]\nsystem= "qmake"\nproject_file= "missing.pro"\n')
        with self.assertRaises(ConfigError):
            layout.qmake_project_file(config, self.tmp)

    def test_detect_arch_unknown_pe_machine_raises_pack_error(self):
        """Windows 上 PE 机器类型未知且无显式覆盖时抛 PackError。"""
        path = write_pe(os.path.join(self.tmp, "unknown.exe"), [],
                        machine=0x1234)
        config = self._config("")
        with fake_host(True):
            with self.assertRaises(PackError):
                layout.detect_arch(config, path, commands=self.chain.runner)


    def test_find_windeployqt_skips_prefix_without_candidate(self):
        """prefix/bin 没有候选时继续查 qmake/PATH。"""
        prefix = os.path.join(self.tmp, "emptyqt")
        os.makedirs(os.path.join(prefix, "bin"))
        config = self._config('[qt]\nprefix= %s\n' % toml_quote(prefix))
        self.assertEqual(
            os.path.normcase(self.chain.bin.tool_path("windeployqt")),
            os.path.normcase(layout.find_windeployqt(config, commands=self.chain.runner)))

    def test_install_mode_defaults_to_auto(self):
        """未配置 [build] install 时默认 auto，探测安装目标。"""
        self.assertEqual("auto", layout.install_mode(self._config("")))

    def test_install_mode_rejects_unknown_value(self):
        """拼写错误不当成 true/false 静默处理，加载期按配置错误报出。"""
        with self.assertRaises(ConfigError):
            self._config('[build]\ninstall= "maybe"\n')

    def test_resolve_install_prefix_prefers_explicit_value(self):
        """显式 install_prefix 优先于平台默认。"""
        config = self._config('[build]\ninstall_prefix= "C:/stage"\n')
        with fake_host(True):
            self.assertEqual("C:/stage", layout.resolve_install_prefix(config))
        with fake_host(False):
            self.assertEqual(
                "C:/stage", layout.resolve_install_prefix(config, "/opt/demo"))

    def test_resolve_install_prefix_uses_platform_defaults(self):
        """Windows 默认 /，POSIX 回退 install_dir，都没有时为空。"""
        config = self._config("")
        with fake_host(True):
            self.assertEqual("/", layout.resolve_install_prefix(config, ""))
        with fake_host(False):
            self.assertEqual(
                "/opt/demo",
                layout.resolve_install_prefix(config, "/opt/demo"))
            self.assertEqual("", layout.resolve_install_prefix(config, ""))

    def test_validate_install_prefix_accepts_safe_values(self):
        """空值、根前缀与规范化绝对路径都通过校验。"""
        for text in ("", "/", "/opt/demo"):
            layout.validate_install_prefix(
                self._config(
                    '[build]\ninstall_prefix= %s\n' % toml_quote(text)))
        if host.is_windows():
            layout.validate_install_prefix(
                self._config('[build]\ninstall_prefix= "C:/stage"\n'))

    def test_validate_install_prefix_rejects_relative_path(self):
        """相对路径是配置错误：安装前缀必须是目标机绝对路径。"""
        config = self._config('[build]\ninstall_prefix= "stage"\n')
        with self.assertRaises(ConfigError):
            layout.validate_install_prefix(config)

    def test_validate_install_prefix_rejects_parent_escape(self):
        """含 .. 的前缀是配置错误，避免安装逃出目标目录。"""
        config = self._config(
            '[build]\ninstall_prefix= "C:/stage/../outside"\n')
        with self.assertRaises(ConfigError):
            layout.validate_install_prefix(config)

    def test_validate_install_prefix_rejects_unnormalized_path(self):
        """未规范化的前缀是配置错误，避免同一配置解析出不同目录。"""
        config = self._config('[build]\ninstall_prefix= "C:/stage//sub"\n')
        with self.assertRaises(ConfigError):
            layout.validate_install_prefix(config)

    def test_validate_install_prefix_rejects_trailing_slash(self):
        """P7：末尾斜杠同样"未规范化"，与 [package].install_dir 口径一致。

        旧实现比较前对两边都 ``rstrip("/")``，``/opt/app/``、``/opt/app//``
        都被静默接受；同类路径在 ``[package].install_dir`` 上会被拒绝。
        """
        for value in ("/opt/app/", "/opt/app//"):
            config = self._config(
                '[build]\ninstall_prefix= %s\n' % toml_quote(value))
            with self.assertRaises(ConfigError, msg=value):
                layout.validate_install_prefix(config)

    def test_validate_install_prefix_accepts_normalized_path_without_slash(self):
        """回归：去掉尾斜杠的同一路径仍通过校验。"""
        layout.validate_install_prefix(
            self._config('[build]\ninstall_prefix= "/opt/app"\n'))


if __name__ == "__main__":
    unittest.main()
