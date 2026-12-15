# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.build.builder`` 的单元测试：构建流程的公开行为与外部 argv 契约。"""

import os
import shutil
import tempfile
import unittest
import unittest.mock as mock


from tests.support.pkg.binaries import (default_install_dir, executable_name,
                                    write_binary)
from tests.support.pkg.fake_command import (DEFAULT_TOOLS, tool,
                                        use_fake_toolchain,
                                        write_build_effect,
                                        write_install_effect)
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fs import ensure_parent, toml_quote, write_text

from cxx_tools.pkg import Config, ConfigError, PackError, layout
from cxx_tools.pkg.build import builder as builder_module
from cxx_tools.pkg.build.builder import Builder
from cxx_tools.pkg.stage.stager import Stager


class TestBuilder(unittest.TestCase):
    """Builder.build() 的端到端行为；外部命令由替身记录与编排。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-builder-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(
            self, self.tmp, tools=DEFAULT_TOOLS + ("qmake",))
        self.prebuilt = write_binary(os.path.join(self.tmp, "prebuilt"))
        self.source = os.path.join(self.tmp, "project")
        os.makedirs(self.source)
        write_text(os.path.join(self.source, "CMakeLists.txt"), "")
        write_text(os.path.join(self.source, "app.pro"), "")

    def _config(self, text):
        """写一份配置并加载。"""
        return Config(write_text(os.path.join(self.tmp, "cxx_pkg.toml"), text))

    def _builder(self, config, install_dir=None, no_build=False,
                 jobs=4):
        """构造 Builder 与真实 Stager。"""
        if install_dir is None:
            install_dir = default_install_dir()
        root = os.path.join(self.tmp, "stage")
        if not os.path.isdir(root):
            os.makedirs(root)
        stager = Stager(root, install_dir, commands=self.chain.runner)
        stager.prepare()
        return Builder(config, stager, "demo", no_build, jobs, commands=self.chain.runner)

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，用于模拟工具缺失。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir

    def _cmake_config(self, extra=""):
        """写一份 CMake 构建模式配置（extra 追加在 [build] 段内）。"""
        return self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\ntarget= "demo"\n%s\n'
            '[package]\nformats= ["tar.gz"]\n' % extra)

    def _qmake_config(self, extra=""):
        """写一份 qmake 构建模式配置（extra 追加在 [build] 段内）。

        ``make`` 写成假工具链里的绝对路径：产品对字面 ``make`` 做平台映射
        （R3C-4，Windows 上换成 mingw32-make），用绝对路径既保持"调用的是
        假 make"的用例意图，也不依赖宿主平台。
        """
        return self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "qmake"\n'
            'make= %s\nsource= "project"\n'
            'project_file= "project/app.pro"\ntarget= "demo"\n%s\n'
            '[package]\nformats= ["tar.gz"]\n' % (
                toml_quote(self.chain.bin.tool_path("make")), extra))

    def _build_dir(self):
        """返回并创建构建目录。"""
        build_dir = os.path.join(self.tmp, "build")
        if not os.path.isdir(build_dir):
            os.makedirs(build_dir)
        return build_dir

    def _write_build_files(self, ninja_text=None, makefile_text=None):
        """在构建目录写生成器文件，供 ``install = auto`` 探测。"""
        build_dir = self._build_dir()
        if ninja_text is not None:
            write_text(os.path.join(build_dir, "build.ninja"), ninja_text)
        if makefile_text is not None:
            write_text(os.path.join(build_dir, "Makefile"), makefile_text)

    def _expect_configure_build(self):
        """登记 configure 在构建目录产出可执行文件的副作用。"""
        build_dir = self._build_dir()
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "-S" in call.command),
            effect=write_build_effect(build_dir, "demo"))

    def _expect_cmake_install(self, prefix=None):
        """登记 cmake --install：把安装产物写进 staging。"""
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "--install" in call.command),
            effect=write_install_effect(prefix or default_install_dir(),
                                        "demo"))

    def _expect_make_build(self):
        """登记 qmake 的 make 构建：在构建目录产出可执行文件（非 install）。"""
        build_dir = self._build_dir()
        self.chain.runner.expect(
            lambda call: (tool("make")(call) and "install" not in call.command),
            effect=write_build_effect(build_dir, "demo"))

    def _expect_make_install(self):
        """登记 qmake 的 make install：把安装产物写进 staging。"""
        self.chain.runner.expect(
            lambda call: (tool("make")(call) and "install" in call.command),
            effect=write_install_effect(default_install_dir(), "demo"))

    def _expect_install_data_only(self, cleanup_build_dir=False):
        """登记 cmake --install 只往 staging 写数据文件（不产出主程序）。

        Args:
            cleanup_build_dir (bool): 副作用里顺带删掉构建目录，模拟回退失败。
        """
        build_dir = os.path.join(self.tmp, "build")

        def install_effect(call):
            relative = os.path.join(call.env["DESTDIR"], "share", "data.txt")
            ensure_parent(relative)
            write_text(relative, "data\n")
            if cleanup_build_dir and os.path.isdir(build_dir):
                shutil.rmtree(build_dir)

        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "--install" in call.command),
            effect=install_effect)

    def test_build_cmake_install_false_skips_install_and_prefix(self):
        """install = false：不传安装前缀、不执行安装，直接收构建产物。"""
        self._write_build_files(ninja_text="build all: phony demo\n")
        self._expect_configure_build()
        builder = self._builder(self._cmake_config('install= false\n'))
        path = builder.build()
        self.assertEqual(executable_name("demo"), os.path.basename(path))
        commands = self.chain.runner.commands()
        configure = [command for command in commands if "-S" in command][0]
        self.assertFalse([item for item in configure
                          if item.startswith("-DCMAKE_INSTALL_PREFIX=")])

    def test_build_cmake_auto_without_install_target_skips_install(self):
        """install = auto 且构建系统没有 install 目标时跳过安装。"""
        self._write_build_files(ninja_text="build all: phony demo\n")
        self._expect_configure_build()
        builder = self._builder(self._cmake_config('install= "auto"\n'))
        path = builder.build()
        self.assertTrue(os.path.isfile(path))
        self.assertFalse([call for call in self.chain.calls()
                          if "--install" in call.command])

    def test_build_cmake_auto_install_target_uses_prefix_override(self):
        """install = auto 且有 install 目标时用 cmake --install --prefix 覆盖前缀。"""
        self._write_build_files(
            ninja_text="build install: phony CMakeFiles/install.util\n")
        self._expect_configure_build()
        self._expect_cmake_install()
        config = self._cmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        install_calls = [call for call in self.chain.calls()
                         if "--install" in call.command]
        self.assertEqual(1, len(install_calls))
        command = install_calls[0].command
        expected = layout.resolve_install_prefix(config, default_install_dir())
        self.assertEqual(expected, command[command.index("--prefix") + 1])
        self.assertEqual(os.path.join(self.tmp, "stage"),
                         install_calls[0].env.get("DESTDIR"))

    def test_build_cmake_auto_makefile_install_target_is_detected(self):
        """Makefile 生成器通过 install: 规则判定存在安装目标。"""
        self._write_build_files(makefile_text="install: preinstall\n")
        self._expect_configure_build()
        self._expect_cmake_install()
        path = self._builder(self._cmake_config('install= "auto"\n')).build()
        self.assertTrue(os.path.isfile(path))
        self.assertTrue([call for call in self.chain.calls()
                         if "--install" in call.command])

    def test_build_cmake_auto_unknown_generator_skips_install(self):
        """生成器文件无法判定时保守跳过安装并告警。"""
        self._expect_configure_build()
        path = self._builder(self._cmake_config('install= "auto"\n')).build()
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(any("cannot detect an install target" in message
                            for message in self.chain.warnings))

    def test_build_cmake_auto_legacy_cmake_skips_install(self):
        """CMake < 3.15 无法安装期覆盖前缀时跳过安装，而不是打出嵌套包。"""
        self.chain.runner.cmake_version = "3.14.0"
        self._write_build_files(ninja_text="build install: phony x\n")
        self._expect_configure_build()
        path = self._builder(self._cmake_config('install= "auto"\n')).build()
        self.assertTrue(os.path.isfile(path))
        messages = " ".join(self.chain.warnings)
        self.assertIn("cannot override the install prefix", messages)
        # auto 模式退回构建产物；提示不能错写成 install = true 的要求。
        self.assertIn("[build] install = auto", messages)
        self.assertNotIn("[build] install = true", messages)
        self.assertFalse([call for call in self.chain.calls()
                          if "--install" in call.command])

    def test_build_cmake_install_without_app_reports_staging_entries(self):
        """auto 下安装只装数据文件时告警列出 staging 顶层条目并回退。"""
        self._write_build_files(ninja_text="build install: phony x\n")
        self._expect_configure_build()
        self._expect_install_data_only()
        path = self._builder(
            self._cmake_config('install= "auto"\n')).build()
        self.assertTrue(os.path.isfile(path))
        messages = " ".join(self.chain.warnings)
        self.assertIn("share", messages)
        self.assertIn("[build] install = false", messages)

    def test_build_cmake_install_true_uses_install_prefix(self):
        """install = true 时显式 install_prefix 进入 --install --prefix。"""
        self._write_build_files(ninja_text="build install: phony x\n")
        self._expect_configure_build()
        config = self._cmake_config(
            'install= true\ninstall_prefix= %s\n'
            % toml_quote(default_install_dir()))
        prefix = layout.resolve_install_prefix(
            config, default_install_dir())
        self._expect_cmake_install(prefix)
        self._builder(config).build()
        configure = [command for command in self.chain.runner.commands()
                     if "-S" in command][0]
        self.assertNotIn("-DCMAKE_INSTALL_PREFIX=", " ".join(configure))
        install = self.chain.runner.command_with("--install")
        self.assertEqual(prefix, install[install.index("--prefix") + 1])

    def test_build_cmake_args_keep_windows_backslash_paths(self):
        """cmake_args 里的 Windows 反斜杠路径作为一个参数原样传给 cmake。"""
        self._write_build_files(ninja_text="build all: phony demo\n")
        self._expect_configure_build()
        config = self._cmake_config(
            'install= false\ncmake_args= %s\n'
            % toml_quote(
                r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3\msvc2019_64"))
        with fake_host(True):
            self._builder(config).build()
        configure = [command for command in self.chain.runner.commands()
                     if "-S" in command][0]
        self.assertIn(
            r"-DCMAKE_PREFIX_PATH=C:\Qt\6.12.3\msvc2019_64", configure)
        self.assertNotIn("-DCMAKE_PREFIX_PATH=C:Qt6.12.3msvc2019_64",
                         configure)

    def test_build_make_args_tokens_are_passed_through(self):
        """make_args 里非 -jN 的参数透传给原生构建工具（-- 之后）。"""
        self._write_build_files(ninja_text="build all: phony demo\n")
        self._expect_configure_build()
        config = self._cmake_config(
            'install= false\nmake_args= "VERBOSE=1 -j2"\n')
        self._builder(config).build()
        build = self.chain.runner.command_with("--build")
        self.assertIn("VERBOSE=1", build)
        # 并行度由 cmake --parallel 负责，-jN 被替换成 jobs。
        self.assertNotIn("-j2", build)
        self.assertIn("--parallel", build)

    def test_build_cmake_invalid_install_mode_raises_config_error(self):
        """install 取值非法时在加载期按配置错误报出。"""
        with self.assertRaises(ConfigError):
            self._cmake_config('install= "maybe"\n')

    def test_build_prebuilt_copies_binary_into_staging(self):
        """no_build 模式把配置的二进制复制进 staging。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            % toml_quote(self.prebuilt))
        builder = self._builder(config, no_build=True)
        path = builder.build()
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(executable_name("demo"), os.path.basename(path))

    def test_build_prebuilt_without_binary_raises_config_error(self):
        """no_build 但没有 binary 是配置错误。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n')
        with self.assertRaises(ConfigError):
            self._builder(config, no_build=True).build()

    def test_build_cmake_runs_configure_build_install(self):
        """CMake 构建：配置、构建、安装依次执行，安装产物收进 staging。"""
        self._expect_cmake_install()
        config = self._cmake_config('install= true\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(executable_name("demo"), os.path.basename(path))
        commands = self.chain.runner.commands()
        self.assertTrue(any("-DCMAKE_BUILD_TYPE=Release" in item
                            for item in commands))
        install = self.chain.runner.command_with("--install")
        self.assertIn("cmake", install[0])

    def test_build_cmake_install_env_points_at_staging(self):
        """CMake 安装用 DESTDIR 把安装结果收进 staging（外部契约）。"""
        self._expect_cmake_install()
        config = self._cmake_config('install= true\n')
        self._builder(config).build()
        install_calls = [call for call in self.chain.calls()
                         if "--install" in call.command]
        self.assertEqual(os.path.join(self.tmp, "stage"),
                         install_calls[0].env.get("DESTDIR"))

    def test_build_cmake_jobs_use_parallel_argument(self):
        """jobs 通过 cmake --parallel N 传递（CMake >= 3.12 契约）。"""
        config = self._cmake_config('install= true\n')
        self._expect_cmake_install()
        self._builder(config, jobs=5).build()
        build = [command for command in self.chain.runner.commands()
                 if "--build" in command and "install" not in command][0]
        self.assertEqual("5", build[build.index("--parallel") + 1])

    def test_qmake_jobs_skip_nmake(self):
        """make_args 里的 -j 只对接受它的 make 系工具追加。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "qmake"\nmake= "make"\n'
            'make_args= "-j9 VERBOSE=1"\nsource= "project"\n'
            'project_file= "project/app.pro"\ntarget= "demo"\n\n'
            '[package]\nformats= ["tar.gz"]\n')
        builder = self._builder(config, jobs=2)
        self.assertEqual(["VERBOSE=1"], builder._make_args("nmake"))
        self.assertEqual(["VERBOSE=1", "-j2"], builder._make_args("make"))

    def test_build_cmake_legacy_does_not_guess_native_jobs(self):
        """旧版 CMake（<3.12）不替原生生成器猜 -j，避免 nmake/MSBuild 失败。"""
        self.chain.runner.cmake_version = "3.10.0"
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "install" in call.command),
            effect=write_install_effect(default_install_dir(), "demo"))
        config = self._cmake_config('install= true\n')
        self._builder(config, jobs=2).build()
        build = [command for command in self.chain.runner.commands()
                 if "--build" in command and "install" not in command][0]
        self.assertNotIn("-j2", build)

    def test_build_cmake_unparseable_version_uses_modern_install(self):
        """无法解析 cmake 版本时按现代安装处理，不退化成旧版分支。"""
        self.chain.runner.cmake_version = "garbage"
        self._write_build_files(ninja_text="build install: phony x\n")
        self._expect_configure_build()
        prefix = default_install_dir()
        self._expect_cmake_install(prefix)
        config = self._cmake_config('install= true\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        install = self.chain.runner.command_with("--install")
        self.assertIn("--prefix", install)

    def test_build_cmake_legacy_configure_runs_in_build_dir(self):
        """旧版 CMake 的 `cmake <source>` 必须在构建目录执行。"""
        self.chain.runner.cmake_version = "3.10.0"
        build_dir = os.path.join(self.tmp, "build")
        os.makedirs(build_dir)
        write_binary(os.path.join(build_dir, "demo"))
        config = self._cmake_config('install= false\n')
        self._builder(config).build()
        configure = next(
            call for call in self.chain.calls()
            if tool("cmake")(call) and "-S" not in call.command
            and "--version" not in call.command
            and "--build" not in call.command)
        self.assertEqual(build_dir, configure.cwd)

    def test_build_cmake_detached_prefix_path_define_is_not_duplicated(self):
        """`-D CMAKE_PREFIX_PATH=...` 也算用户已设置，不再追加 Qt 前缀。"""
        build_dir = os.path.join(self.tmp, "build")
        os.makedirs(build_dir)
        write_binary(os.path.join(build_dir, "demo"))
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\ntarget= "demo"\n'
            'install= false\n'
            'cmake_args= "-D CMAKE_PREFIX_PATH=/opt/custom-qt"\n'
            '[qt]\nprefix= "/opt/qt"\n'
            '[package]\nformats= ["tar.gz"]\n')
        self._builder(config).build()
        configure = [command for command in self.chain.runner.commands()
                     if "-S" in command][0]
        self.assertIn("-D", configure)
        self.assertIn("CMAKE_PREFIX_PATH=/opt/custom-qt", configure)
        self.assertNotIn("-DCMAKE_PREFIX_PATH=/opt/qt", configure)

    def test_build_cmake_multi_config_uses_release_config(self):
        """多配置生成器的构建与安装都带 --config Release。"""
        build_dir = os.path.join(self.tmp, "build")
        os.makedirs(build_dir)
        write_text(os.path.join(build_dir, "CMakeCache.txt"),
                   "CMAKE_CONFIGURATION_TYPES:STRING=Debug;Release\n")
        config = self._cmake_config('install= true\n')
        self._expect_cmake_install()
        self._builder(config).build()
        for command in self.chain.runner.commands():
            if "--build" in command:
                self.assertIn("--config", command)
                self.assertEqual("Release",
                                 command[command.index("--config") + 1])

    def test_build_cmake_install_failure_under_auto_falls_back(self):
        """install=auto 时安装命令失败回退复制构建目录里的可执行文件。"""
        self._expect_configure_build()
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "--install" in call.command),
            returncode=1)
        config = self._cmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(executable_name("demo"), os.path.basename(path))

    def test_build_cmake_install_failure_under_true_raises(self):
        """install=true 时安装失败必须报错，不回退。"""
        self._expect_configure_build()
        self.chain.runner.expect(
            lambda call: (tool("cmake")(call) and "--install" in call.command),
            returncode=1)
        config = self._cmake_config('install= true\n')
        with self.assertRaises(PackError):
            self._builder(config).build()

    def test_build_qmake_install_false_skips_make_install(self):
        """qmake install=false 时不执行 make install，直接收构建产物。"""
        self._expect_make_build()
        config = self._qmake_config('install= false\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertFalse([call for call in self.chain.calls()
                          if "install" in call.command])

    def test_build_qmake_auto_without_install_target_skips_install(self):
        """qmake auto 且检测不到 install 目标时直接收构建产物。"""
        self._expect_make_build()
        config = self._qmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertFalse([call for call in self.chain.calls()
                          if "install" in call.command])

    def test_build_qmake_auto_empty_install_target_skips_install(self):
        """qmake 的空 install: 目标不算安装规则，直接收构建产物。"""
        self._expect_make_build()
        write_text(os.path.join(self.tmp, "build", "Makefile"),
                   "install: FORCE\n")
        config = self._qmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertFalse([call for call in self.chain.calls()
                          if "install" in call.command])

    def test_build_qmake_auto_install_recipe_runs_install(self):
        """qmake install: 目标含 recipe 时按 auto 执行安装。"""
        self._expect_make_build()
        write_text(
            os.path.join(self.tmp, "build", "Makefile"),
            "install_target: first FORCE\n\t@echo install\n\n"
            "install: install_target FORCE\n")
        self._expect_make_install()
        config = self._qmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertTrue([call for call in self.chain.calls()
                         if "install" in call.command])

    def test_build_qmake_install_true_failure_raises(self):
        """qmake install=true 时安装命令失败必须报错。"""
        self.chain.runner.expect(
            lambda call: (tool("make")(call) and "install" in call.command),
            returncode=1)
        config = self._qmake_config('install= true\n')
        with self.assertRaises(PackError):
            self._builder(config).build()

    def test_build_qmake_install_true_missing_app_raises(self):
        """qmake install=true 安装未产出主程序时报错。"""
        def install_effect(call):
            relative = os.path.join(
                call.env["INSTALL_ROOT"], "share", "data.txt")
            ensure_parent(relative)
            write_text(relative, "data\n")

        self.chain.runner.expect(
            lambda call: (tool("make")(call) and "install" in call.command),
            effect=install_effect)
        config = self._qmake_config('install= true\n')
        with self.assertRaises(PackError):
            self._builder(config).build()

    def test_build_qmake_runs_make_with_install_root(self):
        """qmake 流程：qmake 生成 Makefile，make 安装到 INSTALL_ROOT。"""
        self._expect_make_install()
        config = self._qmake_config('install= true\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        commands = self.chain.runner.commands()
        self.assertTrue(any(os.path.basename(command[0]).lower().startswith(
            "qmake") for command in commands))
        install_calls = [call for call in self.chain.calls()
                         if "install" in call.command]
        # Windows 上 INSTALL_ROOT 以正斜杠传递（MSYS sh 会吃掉反斜杠）。
        self.assertEqual(
            builder_module._make_install_root(
                os.path.join(self.tmp, "stage")),
            install_calls[0].env.get("INSTALL_ROOT"))

    def test_build_qmake_auto_ignores_recursive_release_install_branch(self):
        """P-K1 反向：只有顶层 release-install 递归分支不算安装规则。

        没有 INSTALLS 的工程也会生成 ``install: release-install`` 与
        ``release-install: $(MAKE) -f Makefile.Release install``；把这种递归
        目标当成安装 recipe 会白跑一次 make install（子 Makefile 里并没有
        安装 recipe）。真正的安装 recipe 只由 ``install_*`` 目标承载。
        """
        self._expect_make_build()
        build_dir = self._build_dir()
        write_text(os.path.join(build_dir, "Makefile"),
                   "install: release-install\n\n"
                   "release-install: FORCE\n"
                   "\t$(MAKE) -f Makefile.Release install\n")
        write_text(os.path.join(build_dir, "Makefile.Release"),
                   "install:  FORCE\n")
        config = self._qmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertFalse([call for call in self.chain.calls()
                          if "install" in call.command])

    def test_build_qmake_auto_detects_sub_makefile_install_target(self):
        """P-K1：Windows 布局的 Makefile.Release 里的 install_target 被识别。

        顶层 Makefile 只有 install 依赖、没有 recipe；真正的安装 recipe 在
        子 Makefile 里。只读顶层 Makefile 会把"有安装规则"误判成"没有"，
        静默丢掉 INSTALLS 载荷。
        """
        self._expect_make_build()
        build_dir = self._build_dir()
        write_text(os.path.join(build_dir, "Makefile"),
                   "install: release-install\n\n"
                   "release-install: FORCE\n\n"
                   "uninstall: release-uninstall\n")
        write_text(
            os.path.join(build_dir, "Makefile.Release"),
            "install_target: first FORCE\n"
            "\t-$(INSTALL_FILE) $(DESTDIR_TARGET) "
            "$(INSTALL_ROOT)/bin/demo\n"
            "install: install_target FORCE\n")
        self._expect_make_install()
        config = self._qmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        install_calls = [call for call in self.chain.calls()
                         if "install" in call.command]
        self.assertEqual(1, len(install_calls))

    def test_build_qmake_no_install_rules_still_falls_back(self):
        """P-K1 反向：只有空 install: 目标的工程仍走回退（不误判有规则）。"""
        self._expect_make_build()
        build_dir = self._build_dir()
        write_text(os.path.join(build_dir, "Makefile"),
                   "install: FORCE\n\nall: FORCE\n")
        write_text(os.path.join(build_dir, "Makefile.Release"),
                   "install_target: first FORCE\n")
        config = self._qmake_config('install= "auto"\n')
        path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        self.assertFalse([call for call in self.chain.calls()
                          if "install" in call.command])

    def test_build_qmake_install_success_but_nothing_installed_raises(self):
        """P-K1：make install 返回 0 但 staging 没增加时报可操作错误。"""
        self._expect_make_build()
        build_dir = self._build_dir()
        write_text(os.path.join(build_dir, "Makefile"),
                   "install_target: first FORCE\n"
                   "\t-.$(INSTALL_FILE) x $(INSTALL_ROOT)/bin/demo\n")
        config = self._qmake_config('install= true\n')
        with self.assertRaises(PackError) as caught:
            self._builder(config).build()
        message = str(caught.exception)
        self.assertIn("installed nothing", message)
        self.assertIn("INSTALL_ROOT", message)

    def test_build_qmake_install_root_forward_slashes_on_windows(self):
        """P-K1：Windows 上 INSTALL_ROOT 以正斜杠传给 make（环境+命令行）。"""
        self._expect_make_build()
        build_dir = self._build_dir()
        write_text(os.path.join(build_dir, "Makefile"),
                   "install_target: first FORCE\n"
                   "\t-$(INSTALL_FILE) x $(INSTALL_ROOT)/bin/demo\n")
        self._expect_make_install()
        config = self._qmake_config('install= true\n')
        with fake_host(True):
            path = self._builder(config).build()
        self.assertTrue(os.path.isfile(path))
        install_calls = [call for call in self.chain.calls()
                         if "install" in call.command]
        self.assertTrue(install_calls)
        command = install_calls[0].command
        root = install_calls[0].env.get("INSTALL_ROOT", "")
        self.assertTrue(root)
        self.assertNotIn("\\", root)
        self.assertIn("INSTALL_ROOT=" + root, command)

    def test_build_missing_cmake_raises_config_error(self):
        """构建模式缺 cmake 是配置错误。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("cmake")
        config = self._cmake_config('install= true\n')
        with self.assertRaises(ConfigError):
            self._builder(config).build()


    def test_build_unsupported_system_raises_pack_error(self):
        """构建系统不受支持时收敛为 PackError。"""
        config = self._config(
            '[project]\nname= "demo"\n\n[build]\nsystem= "cmake"\n'
            'source= "project"\ntarget= "demo"\n')
        builder = self._builder(config)
        with mock.patch("cxx_tools.pkg.build.builder.detect_system",
                        return_value="meson"):
            with self.assertRaises(PackError):
                builder.build()

    def test_build_cmake_without_install_output_falls_back_to_build_dir(self):
        """安装只产出数据文件时回退到构建目录里的可执行文件。"""
        config = self._cmake_config('install= "auto"\n')
        builder = self._builder(config)
        self._expect_configure_build()
        self._expect_install_data_only()
        path = builder.build()
        self.assertEqual(executable_name("demo"), os.path.basename(path))

    def test_build_cmake_fallback_without_build_dir_reraises(self):
        """回退时构建目录不存在则保留原始 PackError。"""
        config = self._cmake_config('install= "auto"\n')
        builder = self._builder(config)
        self._write_build_files(ninja_text="build install: phony x\n")
        self._expect_configure_build()
        self._expect_install_data_only(cleanup_build_dir=True)
        with self.assertRaises(PackError):
            builder.build()


class TestMakeInstallRoot(unittest.TestCase):
    """P-K1：INSTALL_ROOT 在 Windows 上转换为正斜杠。"""

    def test_posix_path_is_unchanged(self):
        """POSIX 路径原样返回。"""
        self.assertEqual("/tmp/stage",
                         builder_module._make_install_root("/tmp/stage"))

    def test_windows_backslashes_become_forward_slashes(self):
        """Windows 反斜杠路径转正斜杠（MSYS sh 不再吃掉反斜杠）。"""
        with fake_host(True):
            self.assertEqual(
                "C:/Users/x/dist/stage",
                builder_module._make_install_root(
                    "C:\\Users\\x\\dist\\stage"))


class TestFallbackBinaryNaming(unittest.TestCase):
    """install 规则缺失时的回退：构建产物按目标名挑选。

    多目标工程（库 + 测试 + 示例）的产物散在子目录里，"最短路径优先"的
    第一个往往是测试程序。旧实现复制 ``find_executables()[0]``，包里没有
    主程序，报出来的却是"没有安装主程序"，把真正的配置问题藏起来。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-fallback-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        config = Config(write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "app"\nversion= "1.0.0"\n\n'
            '[build]\nsystem= "cmake"\nsource= "project"\n'
            'target= "demo"\n\n[package]\nformats= ["tar.gz"]\n'))
        root = os.path.join(self.tmp, "stage")
        os.makedirs(root)
        self.stager = Stager(root, default_install_dir(),
                             commands=self.chain.runner)
        self.stager.prepare()
        self.builder = Builder(config, self.stager, "app", False, 4,
                               commands=self.chain.runner)
        self.build_dir = os.path.join(self.tmp, "build")

    def _artifact(self, *parts):
        """在构建目录里写一个可执行产物。"""
        path = os.path.join(self.build_dir, *parts)
        ensure_parent(path)
        return write_binary(path)

    def test_target_name_wins_over_shortest_path(self):
        self._artifact("tests", executable_name("smoke_test"))
        self._artifact("examples", "cpp_demo", executable_name("demo"))
        copied = self.builder._fallback_binary(self.build_dir)
        self.assertEqual(os.path.basename(copied), executable_name("demo"))
        self.assertTrue(os.path.isfile(copied))

    def test_unmatched_names_raise_with_listing(self):
        self._artifact("tests", executable_name("smoke_test"))
        self._artifact("tests", executable_name("other_test"))
        with self.assertRaises(PackError) as caught:
            self.builder._fallback_binary(self.build_dir)
        message = str(caught.exception)
        self.assertIn("demo", message)
        self.assertIn(executable_name("smoke_test"), message)

    def test_flat_build_dir_still_works(self):
        self._artifact(executable_name("demo"))
        copied = self.builder._fallback_binary(self.build_dir)
        self.assertEqual(os.path.basename(copied), executable_name("demo"))


if __name__ == "__main__":
    unittest.main()
