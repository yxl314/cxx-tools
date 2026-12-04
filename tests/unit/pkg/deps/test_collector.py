# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.deps.collector`` 的单元测试：ELF 依赖闭包与收集器选择。"""

import os
import shutil
import tempfile
import unittest


from tests.support.pkg.elf import write_elf
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fake_host import fake_host
from tests.support.pkg.fake_stager import StubStager
from tests.support.pkg.fs import toml_quote, write_text

from cxx_tools.pkg import Config, ConfigError, PackError
from cxx_tools.pkg.deps import collector
from cxx_tools.pkg.deps.windows import WindowsDependencyCollector


class TestCollector(unittest.TestCase):
    """DependencyCollector 的收集行为；readelf/ldd 由替身返回受控输出。"""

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


if __name__ == "__main__":
    unittest.main()
