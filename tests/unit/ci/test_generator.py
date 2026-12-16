# -*- coding: utf-8 -*-
"""ci/generator 的单元测试：生成器探测、多配置/串行语义与配置参数拆分。"""

from pathlib import Path
import tempfile
import unittest


from cxx_tools.ci import generator
from cxx_tools.ci.constants import DEFAULT_BUILD_CONFIG
from cxx_tools.ci.steps import BuildUnit


class TestGeneratorNames(unittest.TestCase):
    """生成器名的多配置/NMake 判定。"""

    def test_multi_config_markers(self):
        for name in ("Visual Studio 18 2026", "Xcode", "Ninja Multi-Config",
                     "visual studio 17 2022", "Ninja Multi-Config Debug"):
            with self.subTest(name=name):
                self.assertTrue(generator.is_multi_config(name))

    def test_single_config_generators_are_not_multi_config(self):
        for name in ("Ninja", "Unix Makefiles", "NMake Makefiles", None, ""):
            with self.subTest(name=name):
                self.assertFalse(generator.is_multi_config(name))

    def test_nmake_is_serial(self):
        self.assertTrue(generator.is_serial("NMake Makefiles"))
        self.assertTrue(generator.is_serial("nmake makefiles jom"))
        self.assertFalse(generator.is_serial("Ninja"))
        self.assertFalse(generator.is_serial(None))


class TestGeneratorFromConfigureArgs(unittest.TestCase):
    """``-G`` 的两种写法与缺省。"""

    def test_separate_value(self):
        self.assertEqual("Visual Studio 18 2026",
                         generator.generator_from_configure_args(
                             ["-G", "Visual Studio 18 2026", "-A", "x64"]))

    def test_attached_value(self):
        self.assertEqual("Ninja",
                         generator.generator_from_configure_args(["-GNinja"]))
        # 值在后面跟随其它参数时也要能取到。
        self.assertEqual("Ninja",
                         generator.generator_from_configure_args(
                             ["-GNinja", "-DCMAKE_BUILD_TYPE=Debug"]))

    def test_single_argument_form(self):
        self.assertEqual("Ninja",
                         generator.generator_from_configure_args(
                             ["-G Ninja"]))

    def test_missing_or_unrelated_args(self):
        self.assertIsNone(generator.generator_from_configure_args([]))
        self.assertIsNone(generator.generator_from_configure_args(None))
        self.assertIsNone(generator.generator_from_configure_args(
            ["-A", "x64", "-DCMAKE_BUILD_TYPE=Release"]))
        # -G 是最后一个参数（没有值）时不越界。
        self.assertIsNone(generator.generator_from_configure_args(["-G"]))


class TestGeneratorFromEnv(unittest.TestCase):
    """环境变量 CMAKE_GENERATOR 的读取（Windows 键名大小写不敏感）。"""

    def test_reads_cmake_generator(self):
        self.assertEqual("Ninja", generator.generator_from_env(
            {"CMAKE_GENERATOR": "Ninja"}))
        self.assertEqual("Visual Studio 18 2026",
                         generator.generator_from_env(
                             {"cmake_generator": "Visual Studio 18 2026"}))
        self.assertIsNone(generator.generator_from_env({"PATH": "/bin"}))
        self.assertIsNone(generator.generator_from_env({}))
        self.assertIsNone(generator.generator_from_env(None))


class TestCmakeCache(unittest.TestCase):
    """CMakeCache.txt 解析与生成器判定。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.build = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_cache(self, text):
        (self.build / "CMakeCache.txt").write_text(text, encoding="utf-8")

    def test_missing_cache_returns_empty(self):
        self.assertEqual({}, generator.read_cmake_cache(str(self.build)))
        self.assertEqual({}, generator.read_cmake_cache(None))

    def test_parses_typed_entries_and_values_with_equals(self):
        self._write_cache(
            "# comment\n"
            "// another comment\n"
            "CMAKE_GENERATOR:INTERNAL=Ninja\n"
            "CMAKE_CXX_FLAGS:STRING=-O2 -DX=1\n"
            "\n")
        cache = generator.read_cmake_cache(str(self.build))
        self.assertEqual("Ninja", cache["CMAKE_GENERATOR"])
        self.assertEqual("-O2 -DX=1", cache["CMAKE_CXX_FLAGS"])

    def test_cache_multi_config_configuration_types(self):
        self._write_cache(
            "CMAKE_GENERATOR:INTERNAL=Visual Studio 18 2026\n"
            "CMAKE_CONFIGURATION_TYPES:STRING=Debug;Release\n")
        info = generator.resolve_generator([], str(self.build))
        self.assertEqual("Visual Studio 18 2026", info.name)
        self.assertTrue(info.multi_config)
        self.assertFalse(info.serial)

    def test_configuration_types_alone_makes_it_multi_config(self):
        # 生成器名不可识别但缓存声明了多配置类型列表：按多配置处理。
        self._write_cache("CMAKE_CONFIGURATION_TYPES:STRING=Debug;Release\n")
        info = generator.resolve_generator(None, str(self.build))
        self.assertTrue(info.multi_config)

    def test_nmake_cache_is_serial(self):
        self._write_cache("CMAKE_GENERATOR:INTERNAL=NMake Makefiles\n")
        info = generator.resolve_generator([], str(self.build))
        self.assertTrue(info.serial)
        self.assertFalse(info.multi_config)

    def test_configure_args_win_over_cache(self):
        self._write_cache("CMAKE_GENERATOR:INTERNAL=Visual Studio 18 2026\n")
        info = generator.resolve_generator(["-G", "Ninja"], str(self.build))
        self.assertEqual("Ninja", info.name)
        self.assertFalse(info.multi_config)

    def test_env_used_before_cache(self):
        self._write_cache("CMAKE_GENERATOR:INTERNAL=Ninja\n")
        info = generator.resolve_generator(
            [], str(self.build), env={"CMAKE_GENERATOR": "NMake Makefiles"})
        self.assertEqual("NMake Makefiles", info.name)
        self.assertTrue(info.serial)

    def test_explicit_generator_not_overridden_by_cache_config_types(self):
        """C1：显式 ``-G Ninja`` 不被旧缓存的 CMAKE_CONFIGURATION_TYPES 覆盖。"""
        self._write_cache(
            "CMAKE_GENERATOR:INTERNAL=Visual Studio 18 2026\n"
            "CMAKE_CONFIGURATION_TYPES:STRING=Debug;Release\n")
        info = generator.resolve_generator(["-G", "Ninja"], str(self.build))
        self.assertEqual("Ninja", info.name)
        self.assertFalse(info.multi_config)

    def test_use_cache_false_ignores_cmake_cache(self):
        """C1：use_cache=False 时只按显式来源推断（clean 会删掉缓存）。"""
        self._write_cache(
            "CMAKE_GENERATOR:INTERNAL=Visual Studio 18 2026\n"
            "CMAKE_CONFIGURATION_TYPES:STRING=Debug;Release\n")
        info = generator._resolve_generator([], str(self.build), use_cache=False)
        self.assertIsNone(info.name)
        self.assertFalse(info.multi_config)
        info = generator._resolve_generator(
            ["-G", "Ninja Multi-Config"], str(self.build), use_cache=False)
        self.assertEqual("Ninja Multi-Config", info.name)
        self.assertTrue(info.multi_config)


class TestSplitConfigArgs(unittest.TestCase):
    """build_args 里的 --config/--build-config 拆分。"""

    def test_separate_value(self):
        self.assertEqual(("Release", ["-v"]),
                         generator.split_config_args(
                             ["--config", "Release", "-v"]))

    def test_equals_value(self):
        self.assertEqual(("Release", ["-v"]),
                         generator.split_config_args(
                             ["--config=Release", "-v"]))
        self.assertEqual(("Debug", []),
                         generator.split_config_args(
                             ["--build-config=Debug"]))

    def test_build_config_separate_value(self):
        self.assertEqual(("RelWithDebInfo", ["--", "-j4"]),
                         generator.split_config_args(
                             ["--build-config", "RelWithDebInfo",
                              "--", "-j4"]))

    def test_no_config(self):
        self.assertEqual((None, ["--", "-j4"]),
                         generator.split_config_args(["--", "-j4"]))
        self.assertEqual((None, []), generator.split_config_args([]))
        self.assertEqual((None, []), generator.split_config_args(None))

    def test_dangling_config_flag_is_left_untouched(self):
        self.assertEqual((None, ["--config"]),
                         generator.split_config_args(["--config"]))


class TestBuildConfiguration(unittest.TestCase):
    """构建配置入口的优先级。"""

    def test_default_is_debug(self):
        cfg = {"build_config": {"mode": "auto"}, "build_args": []}
        self.assertEqual(DEFAULT_BUILD_CONFIG,
                         generator.configured_build_config(cfg))
        self.assertIsNone(generator.explicit_build_config(cfg))

    def test_manual_cfg_without_build_config_key(self):
        self.assertEqual(DEFAULT_BUILD_CONFIG,
                         generator.configured_build_config({}))

    def test_explicit_field(self):
        cfg = {"build_config": {"mode": "auto", "config": "Release",
                                "config_explicit": True},
               "build_args": []}
        self.assertEqual("Release", generator.configured_build_config(cfg))
        self.assertEqual("Release", generator.explicit_build_config(cfg))

    def test_build_args_config_overrides_default(self):
        cfg = {"build_config": {"mode": "auto"},
               "build_args": ["--config", "RelWithDebInfo"]}
        self.assertEqual("RelWithDebInfo",
                         generator.configured_build_config(cfg))
        self.assertEqual("RelWithDebInfo",
                         generator.explicit_build_config(cfg))

    def test_explicit_field_wins_over_build_args(self):
        cfg = {"build_config": {"mode": "auto", "config": "Release",
                                "config_explicit": True},
               "build_args": ["--config", "Debug"]}
        self.assertEqual("Release", generator.configured_build_config(cfg))

    def test_unit_build_args_used_when_given(self):
        cfg = {"build_config": {"mode": "auto"},
               "build_args": ["--config", "Release"]}
        self.assertEqual("RelWithDebInfo",
                         generator.configured_build_config(
                             cfg, ["--config", "RelWithDebInfo"]))


class TestFlagDetection(unittest.TestCase):
    """已有参数检测：避免重复追加。"""

    def test_has_cmake_build_type(self):
        self.assertTrue(generator.has_cmake_build_type(
            ["-DCMAKE_BUILD_TYPE=Release"]))
        self.assertTrue(generator.has_cmake_build_type(
            ["-D", "CMAKE_BUILD_TYPE=Release"]))
        self.assertFalse(generator.has_cmake_build_type(
            ["-DCMAKE_CXX_FLAGS=-O2"]))
        self.assertFalse(generator.has_cmake_build_type([]))

    def test_has_ctest_config(self):
        self.assertTrue(generator.has_ctest_config(["-C", "Debug"]))
        self.assertTrue(generator.has_ctest_config(["-CDebug"]))
        self.assertTrue(generator.has_ctest_config(
            ["--build-config", "Release"]))
        self.assertTrue(generator.has_ctest_config(
            ["--build-config=Release"]))
        self.assertFalse(generator.has_ctest_config(["-V"]))
        self.assertFalse(generator.has_ctest_config(["-C"]))
        self.assertFalse(generator.has_ctest_config([]))


class TestUnitGenerator(unittest.TestCase):
    """构建单元的生成器信息来自它自己的 configure_args/build_dir。"""

    def test_unit_generator_uses_unit_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = BuildUnit(
                label="main", build_dir=tmp, build_system="cmake",
                project_file=str(Path(tmp) / "CMakeLists.txt"),
                configure_args=["-G", "NMake Makefiles"], build_args=[])
            info = generator.unit_generator(unit)
            self.assertTrue(info.serial)
            self.assertFalse(info.multi_config)


if __name__ == "__main__":
    unittest.main()
