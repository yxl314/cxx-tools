# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.deps.windows`` 的单元测试：PE 导入闭包补齐。"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.pkg.fake_config import StubConfig
from tests.support.pkg.fs import write_text
from tests.support.pkg.pe import write_pe

from cxx_tools.pkg import Config, PackError
from cxx_tools.pkg.deps.windows import (WindowsDependencyCollector,
                                  search_directories)


class TestWindows(unittest.TestCase):
    """WindowsDependencyCollector 的公开行为（纯 Python 解析 PE）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-pedeps-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stage = os.path.join(self.tmp, "stage")
        self.libdir = os.path.join(self.tmp, "libs")
        os.makedirs(self.stage)
        os.makedirs(self.libdir)

    def _config(self, text='[project]\nname= "pedeps"\n'):
        """写一份配置并加载。"""
        return Config(write_text(os.path.join(self.tmp, "cxx_tools.pkg.toml"), text))

    def _libs_config(self):
        """把装有测试 DLL 的目录加入 [build] lib_dirs。"""
        return self._config(
            '[project]\nname= "pedeps"\n\n[build]\nlib_dirs= "libs"\n')

    def test_search_directories_include_qt_bin_and_build_dir(self):
        """搜索目录按优先级包含 Qt bin、lib_dirs 与构建目录。"""
        qt = os.path.join(self.tmp, "qt")
        os.makedirs(os.path.join(qt, "bin"))
        os.makedirs(os.path.join(self.tmp, "build"))
        config = self._config(
            '[project]\nname= "pedeps"\n\n[build]\nbuild_dir= "build"\n'
            'lib_dirs= "libs"\n\n[qt]\nprefix= "qt"\n')
        directories = search_directories(config)
        self.assertIn(os.path.join(qt, "bin"), directories)
        self.assertIn(self.libdir, directories)
        self.assertIn(os.path.join(self.tmp, "build"), directories)

    def test_collect_copies_transitive_dependencies(self):
        """传递依赖从搜索目录复制到 staging。"""
        write_pe(os.path.join(self.stage, "app.exe"),
                 ["LIBFOO.DLL", "KERNEL32.dll"])
        write_pe(os.path.join(self.libdir, "libfoo.dll"), ["libbar.dll"])
        write_pe(os.path.join(self.libdir, "libbar.dll"), [])
        target = WindowsDependencyCollector(self._libs_config(), self.stage)
        needed = target.collect()
        self.assertEqual({"libfoo.dll", "libbar.dll"}, needed)
        self.assertTrue(os.path.isfile(
            os.path.join(self.stage, "libfoo.dll")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.stage, "libbar.dll")))

    def test_collect_bundles_delay_load_dependencies(self):
        """delay-load 导入的 DLL 同样从搜索目录补齐。"""
        write_pe(os.path.join(self.stage, "app.exe"), ["KERNEL32.dll"],
                 delay_imports=["libdelayed.dll"])
        write_pe(os.path.join(self.libdir, "libdelayed.dll"), [])
        target = WindowsDependencyCollector(self._libs_config(), self.stage)
        needed = target.collect()
        self.assertEqual({"libdelayed.dll"}, needed)
        self.assertTrue(os.path.isfile(
            os.path.join(self.stage, "libdelayed.dll")))

    def test_collect_reports_missing_dependency_with_referrer(self):
        """缺失依赖报错时带上 DLL 名与引用者。"""
        write_pe(os.path.join(self.stage, "app.exe"), ["libmissing.dll"])
        target = WindowsDependencyCollector(self._config(), self.stage)
        with self.assertRaises(PackError) as context:
            target.collect()
        self.assertIn("libmissing.dll", str(context.exception))
        self.assertIn("app.exe", str(context.exception))

    def test_collect_skips_system_dlls(self):
        """系统 DLL 不复制进包。"""
        write_pe(os.path.join(self.stage, "app.exe"),
                 ["KERNEL32.dll", "api-ms-win-crt-runtime-l1-1-0.dll"])
        target = WindowsDependencyCollector(self._config(), self.stage)
        self.assertEqual(set(), target.collect())
        self.assertEqual(["app.exe"], sorted(os.listdir(self.stage)))

    def test_collect_plugin_subdirectory_deps_go_to_package_root(self):
        """Qt 插件在子目录时，其依赖按主进程规则补到包根目录。"""
        write_pe(os.path.join(self.stage, "app.exe"), [])
        write_pe(os.path.join(self.stage, "imageformats", "qjpeg.dll"),
                 ["libjpeg-8.dll"])
        write_pe(os.path.join(self.libdir, "libjpeg-8.dll"), [])
        target = WindowsDependencyCollector(self._libs_config(), self.stage)
        self.assertEqual({"libjpeg-8.dll"}, target.collect())
        self.assertTrue(os.path.isfile(
            os.path.join(self.stage, "libjpeg-8.dll")))
        self.assertFalse(os.path.isfile(os.path.join(
            self.stage, "imageformats", "libjpeg-8.dll")))

    def test_collect_tool_subdirectory_deps_go_next_to_tool(self):
        """子目录里的独立工具 exe 按自己的目录解析依赖。"""
        write_pe(os.path.join(self.stage, "app.exe"), [])
        write_pe(os.path.join(self.stage, "bin", "tools", "tool.exe"),
                 ["helper.dll"])
        write_pe(os.path.join(self.libdir, "helper.dll"), ["deep.dll"])
        write_pe(os.path.join(self.libdir, "deep.dll"), [])
        target = WindowsDependencyCollector(self._libs_config(), self.stage)
        self.assertEqual({"helper.dll", "deep.dll"}, target.collect())
        self.assertTrue(os.path.isfile(
            os.path.join(self.stage, "bin", "tools", "helper.dll")))
        self.assertFalse(os.path.isfile(
            os.path.join(self.stage, "helper.dll")))

    def test_collect_main_program_in_subdirectory(self):
        """主程序装在 bin/ 时，插件依赖补到主程序旁。"""
        app = write_pe(os.path.join(self.stage, "bin", "app.exe"), [])
        write_pe(os.path.join(self.stage, "bin", "platforms", "qwindows.dll"),
                 ["libfoo.dll"])
        write_pe(os.path.join(self.libdir, "libfoo.dll"), [])
        target = WindowsDependencyCollector(
            self._libs_config(), self.stage, app)
        self.assertEqual({"libfoo.dll"}, target.collect())
        self.assertTrue(os.path.isfile(
            os.path.join(self.stage, "bin", "libfoo.dll")))

    def test_collect_adjacent_dll_counts_as_provided(self):
        """工具目录里自带的 DLL 不重复复制。"""
        write_pe(os.path.join(self.stage, "app.exe"), [])
        write_pe(os.path.join(self.stage, "bin", "engine", "engine.exe"),
                 ["VCOMP140.DLL"])
        write_pe(os.path.join(self.stage, "bin", "engine", "vcomp140.dll"),
                 [])
        target = WindowsDependencyCollector(self._config(), self.stage)
        self.assertEqual(set(), target.collect())

    def test_collect_missing_plugin_dependency_reports_it(self):
        """插件缺失依赖时报出插件名。"""
        write_pe(os.path.join(self.stage, "app.exe"), [])
        write_pe(os.path.join(self.stage, "imageformats", "qjpeg.dll"),
                 ["libmissing.dll"])
        target = WindowsDependencyCollector(self._config(), self.stage)
        with self.assertRaises(PackError) as context:
            target.collect()
        self.assertIn("libmissing.dll", str(context.exception))
        self.assertIn("qjpeg.dll", str(context.exception))

    def test_collect_without_pe_raises_pack_error(self):
        """staging 里没有 PE 文件时报 PackError。"""
        write_text(os.path.join(self.stage, "readme.txt"), "text\n")
        target = WindowsDependencyCollector(self._config(), self.stage)
        with self.assertRaises(PackError):
            target.collect()


    def test_search_directories_skips_empty_build_dir(self):
        """build_dir 为空时不会把默认构建目录加入搜索列表（防御分支）。"""
        config = StubConfig(path_values={("build", "build_dir"): ""})
        self.assertEqual([], search_directories(config))


if __name__ == "__main__":
    unittest.main()
