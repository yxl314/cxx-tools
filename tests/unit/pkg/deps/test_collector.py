# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.deps.collector`` 的单元测试：ELF 依赖闭包与收集器选择。"""

import os
import shutil
import tempfile
import unittest
from unittest import mock


from tests.support.pkg.elf import build_elf, write_elf
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fake_stager import StubStager
from tests.support.pkg.fs import toml_quote, write_bytes, write_text
from tests.support.pkg.platform import posix_only, requires_symlinks

from cxx_tools.pkg import Config, ConfigError, PackError
from cxx_tools.pkg.deps import collector
from cxx_tools.pkg.deps.windows import WindowsDependencyCollector


def _read_file(path):
    """读取文件全部字节（测试断言用）。"""
    with open(path, "rb") as stream:
        return stream.read()


class _CollectorFixture(unittest.TestCase):
    """收集器用例的公共夹具：临时目录、假工具链与 staging 布局。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-collector-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.stage = os.path.join(self.tmp, "stage")
        self.app = write_elf(os.path.join(self.stage, "app"))
        self.lib_dir = os.path.join(self.stage, "lib")
        os.makedirs(self.lib_dir)

    def _config(self, text='[project]\nname= "demo"\n'):
        """写一份配置并加载。"""
        return Config(write_text(os.path.join(self.tmp, "cxx_pkg.toml"), text))

    def _restrict_path_to_fake_bin(self):
        """把 PATH 收窄到假 bin 目录，用于模拟工具缺失。"""
        old_path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        os.environ["PATH"] = self.chain.bin.bindir


class TestCollector(_CollectorFixture):
    """DependencyCollector 的收集行为；readelf/ldd 由替身返回受控输出。"""

    def test_is_system_library_matches_system_prefixes(self):
        """常见系统库判为系统库，业务库不判。"""
        for name in ("libc.so.6", "libm.so.6", "ld-linux-x86-64.so.2",
                     "linux-vdso.so.1"):
            self.assertTrue(collector.is_system_library(name), name)
        for name in ("libQt6Core.so.6", "libfoo.so.1"):
            self.assertFalse(collector.is_system_library(name), name)

    def test_make_collector_selects_by_host(self):
        """按宿主平台选择 ELF / PE 收集器。"""
        config = self._config('[build]\nbuild_dir= "."\n')
        stub = StubStager(self.stage, self.lib_dir, self.app)
        with fake_host(False):
            self.assertIsInstance(collector.make_collector(config, stub, commands=self.chain.runner),
                                  collector.DependencyCollector)
        with fake_host(True):
            self.assertIsInstance(collector.make_collector(config, stub, commands=self.chain.runner),
                                  WindowsDependencyCollector)

    def test_collect_native_bundles_needed_library(self):
        """按 readelf NEEDED + ldd 映射把库复制进 lib 目录。"""
        source = os.path.join(self.tmp, "libs", "libfoo.so.1")
        write_elf(source)
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: [libfoo.so.1]\n")
        self.chain.runner.ldd_output = (
            "\tlibfoo.so.1 => %s (0x00007f00)\n" % source)
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app, commands=self.chain.runner)
        needed = target.collect()
        self.assertEqual({"libfoo.so.1"}, needed)
        self.assertTrue(os.path.isfile(
            os.path.join(self.lib_dir, "libfoo.so.1")))

    def test_collect_native_rejects_dependency_with_path_separator(self):
        """DT_NEEDED 带路径分隔符时按明确错误报出，不把文件写到 lib 外。"""
        self.chain.runner.ldd_output = "not a dynamic executable\n"
        for name in ("../../escape.so", "/tmp/escape.so", "sub/lib.so",
                     ".."):
            self.chain.runner.needed_output = (
                " 0x0000000000000001 (NEEDED)  Shared library: [%s]\n"
                % name)
            target = collector.DependencyCollector(
                self._config(), self.lib_dir, self.app, commands=self.chain.runner)
            with self.assertRaises(PackError, msg=name) as caught:
                target.collect()
            self.assertIn("malformed dependency name", str(caught.exception))
        self.assertFalse(os.path.exists(
            os.path.join(self.stage, "escape.so")))
        self.assertFalse(os.path.exists("/tmp/escape.so"))
        self.assertEqual([], os.listdir(self.lib_dir))

    def test_collect_native_unresolved_dependency_raises(self):
        """ldd 解析不到非系统依赖时报 PackError。"""
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: [libmissing.so]\n")
        self.chain.runner.ldd_output = "not a dynamic executable\n"
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app, commands=self.chain.runner)
        with self.assertRaises(PackError):
            target.collect()

    def test_collect_without_app_path_raises_pack_error(self):
        """未设置可执行文件路径时收集器报 PackError。"""
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, "", commands=self.chain.runner)
        with self.assertRaises(PackError):
            target.collect()

    def test_collect_missing_readelf_raises_config_error(self):
        """缺 readelf 时按工具缺失报 ConfigError。"""
        self._restrict_path_to_fake_bin()
        self.chain.bin.remove("readelf")
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app, commands=self.chain.runner)
        with self.assertRaises(ConfigError):
            target.collect()

    def test_collect_static_executable_skips_external_tools(self):
        """静态可执行文件没有动态依赖，不调用 readelf/ldd 也不报工具缺失。"""
        static_app = write_elf(os.path.join(self.stage, "static"),
                               dynamic=False)
        self._restrict_path_to_fake_bin()
        for name in ("readelf", "ldd"):
            self.chain.bin.remove(name)
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, static_app, commands=self.chain.runner)
        self.assertEqual(set(), target.collect())
        self.assertEqual([], self.chain.runner.calls)

    def test_collect_path_static_object_skips_external_tools(self):
        """collect_path 遇到静态 ELF 对象时同样跳过依赖解析。"""
        static_obj = write_elf(
            os.path.join(self.stage, "plugins", "static-helper"),
            dynamic=False)
        self._restrict_path_to_fake_bin()
        for name in ("readelf", "ldd"):
            self.chain.bin.remove(name)
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app, commands=self.chain.runner)
        self.assertEqual(set(), target.collect_path(static_obj))
        self.assertEqual([], self.chain.runner.calls)

    def test_collect_path_bundles_plugin_dependency(self):
        """collect_path 对额外 ELF 对象同样执行闭包收集。"""
        plugin = write_elf(os.path.join(self.stage, "plugins", "libplug.so"))
        source = os.path.join(self.tmp, "libs", "libdep.so.1")
        write_elf(source)
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: [libdep.so.1]\n")
        self.chain.runner.ldd_output = (
            "\tlibdep.so.1 => %s (0x00007f00)\n" % source)
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app, commands=self.chain.runner)
        self.assertEqual({"libdep.so.1"}, target.collect_path(plugin))

    def test_collect_cross_resolves_from_sysroot(self):
        """交叉模式从 sysroot 的 lib 目录解析依赖。"""
        sysroot = os.path.join(self.tmp, "sysroot")
        os.makedirs(os.path.join(sysroot, "lib"))
        source = os.path.join(sysroot, "lib", "libtarget.so.1")
        write_elf(source)
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: [libtarget.so.1]\n")
        config = self._config(
            '[project]\nname= "demo"\n\n[cross]\nenabled= true\n'
            'sysroot= %s\n' % toml_quote(sysroot))
        target = collector.DependencyCollector(config, self.lib_dir, self.app, commands=self.chain.runner)
        self.assertEqual({"libtarget.so.1"}, target.collect())
        self.assertTrue(os.path.isfile(
            os.path.join(self.lib_dir, "libtarget.so.1")))


    def test_collect_path_in_cross_mode_resolves_from_sysroot(self):
        """交叉模式下 collect_path 从 sysroot 解析插件依赖。"""
        sysroot = os.path.join(self.tmp, "sysroot")
        os.makedirs(os.path.join(sysroot, "lib"))
        write_elf(os.path.join(sysroot, "lib", "libdep.so.1"))
        self.chain.runner.needed_output = (
            " 0x0000000000000001 (NEEDED)  Shared library: [libdep.so.1]\n")
        config = self._config(
            '[project]\nname= "demo"\n\n[cross]\nenabled= true\n'
            'sysroot= %s\n' % toml_quote(sysroot))
        target = collector.DependencyCollector(config, self.lib_dir, self.app, commands=self.chain.runner)
        plugin = write_elf(os.path.join(self.stage, "lib", "plugin.so"))
        self.assertEqual({"libdep.so.1"}, target.collect_path(plugin))
        self.assertTrue(os.path.isfile(
            os.path.join(self.lib_dir, "libdep.so.1")))


class _SearchingRunner(object):
    """按 ``LD_LIBRARY_PATH`` 模拟 ldd 搜索的替身命令端口。

    只实现依赖收集需要的 ``readelf -d`` 与 ``ldd``：readelf 按路径返回
    ``needed`` 表里登记的 DT_NEEDED，ldd 按环境变量里的搜索目录查找同名库，
    从而验证"收集器到底把哪些目录交给了 ldd"。

    Args:
        needed (dict[str, list[str]]): 绝对路径 → DT_NEEDED 列表。
        extra_dirs (iterable[str]): 额外的库搜索目录（模拟系统默认路径）。
    """

    def __init__(self, needed, extra_dirs=()):
        self.needed = dict(needed)
        self.extra_dirs = list(extra_dirs)
        self.calls = []

    def run(self, command, cwd=None, env=None, check=True):
        """记录调用并返回受控输出（签名同 CommandPort.run）。"""
        self.calls.append((list(command), dict(env or {})))
        tool = os.path.basename(command[0])
        path = os.path.abspath(command[-1])
        if tool == "readelf":
            return 0, "".join(
                " 0x1 (NEEDED)  Shared library: [%s]\n" % name
                for name in self.needed.get(path, []))
        if tool == "ldd":
            search = list(self.extra_dirs)
            env_paths = (env or {}).get("LD_LIBRARY_PATH", "")
            search.extend(item for item in env_paths.split(os.pathsep) if item)
            lines = []
            for name in self.needed.get(path, []):
                found = ""
                for folder in search:
                    candidate = os.path.join(folder, name)
                    if os.path.isfile(candidate):
                        found = os.path.realpath(candidate)
                        break
                if found:
                    lines.append("\t%s => %s (0x00007f00)" % (name, found))
                else:
                    lines.append("\t%s => not found" % name)
            return 0, "\n".join(lines) + "\n"
        raise AssertionError("unexpected command: %r" % (command,))


class TestCollectorSearchPaths(_CollectorFixture):
    """P1-1/P2-4：依赖搜索目录必须覆盖 staging、构建子目录与配置的 lib_dirs。"""

    def test_collect_native_searches_staging_lib_dir(self):
        """staging 已安装的项目共享库（不在构建目录）能被解析并收集。"""
        app = write_elf(os.path.join(self.stage, "opt", "demo", "bin", "demo"))
        lib_dir = os.path.join(self.stage, "opt", "demo", "lib")
        os.makedirs(lib_dir)
        installed = write_elf(os.path.join(lib_dir, "libcore.so.1"))
        runner = _SearchingRunner({os.path.abspath(app): ["libcore.so.1"]})
        target = collector.DependencyCollector(
            self._config(), lib_dir, app, commands=runner)
        self.assertEqual({"libcore.so.1"}, target.collect())
        self.assertTrue(os.path.isfile(os.path.join(lib_dir, "libcore.so.1")))
        self.assertEqual(_read_file(installed),
                         _read_file(os.path.join(lib_dir, "libcore.so.1")))

    def test_collect_native_searches_build_subdirectories(self):
        """CMake add_subdirectory 布局（build/src/libcore.so）也被搜索。"""
        build = os.path.join(self.tmp, "build")
        os.makedirs(os.path.join(build, "src"))
        write_elf(os.path.join(build, "src", "libcore.so.1"))
        app = write_elf(os.path.join(self.stage, "demo"))
        runner = _SearchingRunner({os.path.abspath(app): ["libcore.so.1"]})
        config = self._config(
            '[project]\nname= "demo"\n[build]\nbuild_dir= %s\n'
            % toml_quote(build))
        target = collector.DependencyCollector(
            config, self.lib_dir, app, commands=runner)
        self.assertEqual({"libcore.so.1"}, target.collect())
        self.assertTrue(os.path.isfile(
            os.path.join(self.lib_dir, "libcore.so.1")))

    def test_collect_path_searches_object_directory(self):
        """额外分析对象自己的目录也参与依赖搜索（同级共享库）。"""
        plugins = os.path.join(self.stage, "plugins")
        os.makedirs(plugins)
        plugin = write_elf(os.path.join(plugins, "libplug.so"))
        write_elf(os.path.join(plugins, "libhelper.so.1"))
        runner = _SearchingRunner({
            os.path.abspath(plugin): ["libhelper.so.1"]})
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app, commands=runner)
        self.assertEqual({"libhelper.so.1"}, target.collect_path(plugin))
        self.assertTrue(os.path.isfile(
            os.path.join(self.lib_dir, "libhelper.so.1")))

    def test_collect_cross_honors_package_lib_dirs(self):
        """cross 模式也从 [package].lib_dirs 解析依赖（与 native 一致）。"""
        libonly = os.path.join(self.tmp, "libonly")
        os.makedirs(libonly)
        write_elf(os.path.join(libonly, "libfoo.so.1"))
        self.chain.runner.needed_output = (
            " 0x1 (NEEDED)  Shared library: [libfoo.so.1]\n")
        config = self._config(
            '[project]\nname= "demo"\n[package]\nlib_dirs= ["libonly"]\n'
            '\n[cross]\nenabled= true\n')
        target = collector.DependencyCollector(
            config, self.lib_dir, self.app, commands=self.chain.runner)
        self.assertEqual({"libfoo.so.1"}, target.collect())
        self.assertTrue(os.path.isfile(
            os.path.join(self.lib_dir, "libfoo.so.1")))

    def test_multi_dependency_closure_walks_build_tree_once(self):
        """R4：同一闭包内多个依赖只扫描构建树一次（性能回退回归）。"""
        build = os.path.join(self.tmp, "build")
        for index, name in enumerate(
                ("liba.so.1", "libb.so.1", "libz.so.1")):
            folder = os.path.join(build, "src%d" % index)
            os.makedirs(folder)
            write_elf(os.path.join(folder, name))
        runner = _SearchingRunner({
            os.path.abspath(self.app): ["liba.so.1"],
            os.path.abspath(os.path.join(self.lib_dir, "liba.so.1")):
                ["libb.so.1"],
            os.path.abspath(os.path.join(self.lib_dir, "libb.so.1")):
                ["libz.so.1"],
        })
        config = self._config(
            '[project]\nname= "demo"\n[build]\nbuild_dir= %s\n'
            % toml_quote(build))
        target = collector.DependencyCollector(
            config, self.lib_dir, self.app, commands=runner)
        real_walk = os.walk
        walks = []

        def counting_walk(*args, **kwargs):
            walks.append(args[0])
            return real_walk(*args, **kwargs)

        with mock.patch("cxx_tools.pkg.deps.collector.os.walk",
                        side_effect=counting_walk):
            self.assertEqual({"liba.so.1", "libb.so.1", "libz.so.1"},
                             target.collect())
        self.assertEqual(1, len(walks), walks)


class TestCollectorCrossSysrootLinks(unittest.TestCase):
    """P1-2：cross 模式下 sysroot 内的绝对符号链接按 sysroot 根解析。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-crosslink-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chain = use_fake_toolchain(self, self.tmp)
        self.stage = os.path.join(self.tmp, "stage")
        self.app = write_elf(os.path.join(self.stage, "demo"))
        self.lib_dir = os.path.join(self.stage, "lib")
        os.makedirs(self.lib_dir)
        self.sysroot = os.path.join(self.tmp, "sysroot")
        os.makedirs(os.path.join(self.sysroot, "usr", "lib"))

    def _config(self, extra=""):
        return Config(write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\n\n[cross]\nenabled= true\n'
            'sysroot= %s\n%s' % (toml_quote(self.sysroot), extra)))

    def _collect(self, needed="libfoo.so.1", extra=""):
        self.chain.runner.needed_output = (
            " 0x1 (NEEDED)  Shared library: [%s]\n" % needed)
        target = collector.DependencyCollector(
            self._config(extra), self.lib_dir, self.app,
            commands=self.chain.runner)
        return target.collect()

    @posix_only("Windows 无 POSIX 符号链接语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_absolute_symlink_resolves_inside_sysroot(self):
        """绝对符号链接指向目标机根：按 sysroot 根解析并复制真实文件。"""
        target_bytes = build_elf() + b"sysroot-target"
        write_bytes(os.path.join(self.sysroot, "usr", "lib",
                                 "libfoo.so.1.2.3"), target_bytes)
        os.symlink("/usr/lib/libfoo.so.1.2.3",
                   os.path.join(self.sysroot, "usr", "lib", "libfoo.so.1"))
        self.assertEqual({"libfoo.so.1"}, self._collect())
        copied = os.path.join(self.lib_dir, "libfoo.so.1")
        self.assertEqual(target_bytes, _read_file(copied))

    @posix_only("Windows 无 POSIX 符号链接语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_absolute_symlink_never_falls_back_to_host_file(self):
        """绝对链接目标只在宿主存在时必须报错，不能静默打包宿主库。"""
        host = os.path.join(self.tmp, "host", "libz.so.1")
        write_bytes(host, build_elf() + b"host-file")
        os.symlink(os.path.abspath(host),
                   os.path.join(self.sysroot, "usr", "lib", "libfoo.so.1"))
        with self.assertRaises(PackError) as caught:
            self._collect()
        self.assertIn("sysroot", str(caught.exception))
        self.assertFalse(os.path.exists(
            os.path.join(self.lib_dir, "libfoo.so.1")))

    @posix_only("Windows 无 POSIX 符号链接语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_relative_symlink_still_resolves_inside_sysroot(self):
        """相对符号链接保持原行为：按链接所在目录解析。"""
        target_bytes = build_elf() + b"relative-target"
        write_bytes(os.path.join(self.sysroot, "usr", "lib",
                                 "libfoo.so.1.2.3"), target_bytes)
        os.symlink("libfoo.so.1.2.3",
                   os.path.join(self.sysroot, "usr", "lib", "libfoo.so.1"))
        self.assertEqual({"libfoo.so.1"}, self._collect())
        self.assertEqual(target_bytes, _read_file(
            os.path.join(self.lib_dir, "libfoo.so.1")))


    @posix_only("Windows 无 POSIX 符号链接语义")
    @requires_symlinks("需要创建符号链接（Windows 无权限/未开开发者模式时跳过）")
    def test_broken_symlink_outside_sysroot_keeps_generic_message(self):
        """R6：sysroot 外的坏链接不能报成 inside cross sysroot。"""
        crosslibs = os.path.join(self.tmp, "crosslibs")
        os.makedirs(crosslibs)
        os.symlink("/nonexistent/libfoo.so.1.2.3",
                   os.path.join(crosslibs, "libfoo.so.1"))
        with self.assertRaises(PackError) as caught:
            self._collect(extra='lib_dirs = ["crosslibs"]\n')
        message = str(caught.exception)
        self.assertIn("dependency is not a regular file", message)
        self.assertNotIn("cross sysroot", message)


class TestCollectorMissingLibraries(_CollectorFixture):
    """P3-5：ldd 报告 not found 时只对需要打包的非系统依赖报错。"""

    def test_missing_system_library_is_skipped(self):
        """系统过滤名单内的库在构建机缺失时跳过，不影响其余依赖收集。"""
        source = os.path.join(self.tmp, "libs", "libfoo.so.1")
        write_elf(source)
        self.chain.runner.needed_output = (
            " 0x1 (NEEDED)  Shared library: [libnsl.so.1]\n"
            " 0x1 (NEEDED)  Shared library: [libfoo.so.1]\n")
        self.chain.runner.ldd_output = (
            "\tlibnsl.so.1 => not found\n"
            "\tlibfoo.so.1 => %s (0x00007f00)\n" % source)
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app,
            commands=self.chain.runner)
        self.assertEqual({"libfoo.so.1"}, target.collect())
        self.assertTrue(os.path.isfile(
            os.path.join(self.lib_dir, "libfoo.so.1")))

    def test_missing_non_system_library_raises(self):
        """需要随包分发的库缺失时仍然报 PackError。"""
        self.chain.runner.needed_output = (
            " 0x1 (NEEDED)  Shared library: [libmissing.so]\n")
        self.chain.runner.ldd_output = "\tlibmissing.so => not found\n"
        target = collector.DependencyCollector(
            self._config(), self.lib_dir, self.app,
            commands=self.chain.runner)
        with self.assertRaises(PackError):
            target.collect()

class TestCollectorCrossSysrootLayouts(_CollectorFixture):
    """P-K4：cross sysroot 的 multiarch/top-triple 库目录要被搜索。"""

    def _sysroot(self):
        sysroot = os.path.join(self.tmp, "sysroot")
        os.makedirs(sysroot)
        return sysroot

    def _collector(self, sysroot):
        config = self._config(
            '[project]\nname= "demo"\n\n[cross]\nenabled= true\n'
            'sysroot= %s\n' % toml_quote(sysroot))
        return collector.DependencyCollector(
            config, self.lib_dir, self.app, commands=self.chain.runner)

    def _write_lib(self, directory, name):
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, name)
        write_bytes(path, build_elf())
        return path

    def test_debian_multiarch_usr_lib_directory_is_searched(self):
        """真实 Debian/Ubuntu 布局 sysroot/usr/lib/<triple> 参与解析。"""
        sysroot = self._sysroot()
        target = self._write_lib(
            os.path.join(sysroot, "usr", "lib", "x86_64-linux-gnu"),
            "libbar.so.2")
        collector_instance = self._collector(sysroot)
        self.assertIn(os.path.dirname(target),
                      collector_instance._cross_library_paths())
        self.assertEqual(target,
                         collector_instance._resolve_cross("libbar.so.2"))

    def test_multiarch_lib_directory_is_searched(self):
        """sysroot/lib/<triple> 也参与解析。"""
        sysroot = self._sysroot()
        target = self._write_lib(
            os.path.join(sysroot, "lib", "aarch64-linux-gnu"),
            "libbar.so.2")
        collector_instance = self._collector(sysroot)
        self.assertEqual(target,
                         collector_instance._resolve_cross("libbar.so.2"))

    def test_top_level_triple_directory_is_searched(self):
        """sysroot/<triple>/lib 与 sysroot/<triple>/usr/lib 参与解析。"""
        sysroot = self._sysroot()
        target = self._write_lib(
            os.path.join(sysroot, "aarch64-linux-gnu", "lib"),
            "libbar.so.2")
        collector_instance = self._collector(sysroot)
        self.assertIn(os.path.dirname(target),
                      collector_instance._cross_library_paths())
        self.assertEqual(target,
                         collector_instance._resolve_cross("libbar.so.2"))

    def test_flat_and_lib64_directories_are_searched(self):
        """扁平 sysroot/lib、sysroot/usr/lib64 布局保持可用。"""
        sysroot = self._sysroot()
        flat = self._write_lib(os.path.join(sysroot, "lib"), "libflat.so.1")
        lib64 = self._write_lib(
            os.path.join(sysroot, "usr", "lib64"), "libwide.so.1")
        collector_instance = self._collector(sysroot)
        paths = collector_instance._cross_library_paths()
        self.assertEqual(flat, collector_instance._resolve_cross("libflat.so.1"))
        self.assertEqual(lib64,
                         collector_instance._resolve_cross("libwide.so.1"))
        self.assertIn(os.path.dirname(lib64), paths)


if __name__ == "__main__":
    unittest.main()
