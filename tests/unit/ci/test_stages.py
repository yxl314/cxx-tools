# -*- coding: utf-8 -*-
"""ci/stages 的 plan 函数、阶段分支与统一执行器测试。"""

from pathlib import Path
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock


from cxx_tools.ci import config, stages
from cxx_tools.ci.errors import StageError
from tests.support.ci.fakes import StubCommand


class _StageTestCase(unittest.TestCase):
    """提供临时项目根目录与常见配置构造。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _project_file(self, build_system):
        if build_system == "cmake":
            path = self.root / "CMakeLists.txt"
            path.write_text("project(x)\n", encoding="utf-8")
        else:
            path = self.root / "app.pro"
            path.write_text("SOURCES += m.cpp\n", encoding="utf-8")
        return str(path)

    def _auto_cfg(self, build_system="cmake"):
        """构造自动构建模式的运行期配置。"""
        return {
            "root": str(self.root),
            "build_system": build_system,
            "project_file": self._project_file(build_system),
            "build": str(self.root / "build"),
            "configure_args": [],
            "build_args": [],
            "build_config": {"mode": "auto"},
            "tools": {
                "cmake": "cmake",
                "qmake": "qmake",
                "make": "make",
                "ctest": "ctest",
            },
            "output": {"build": "all", "test": "all",
                       "dir": str(self.root / "logs")},
            "test": None,
            "test_project": None,
        }

    def _custom_cfg(self):
        """构造自定义 command 构建模式的运行期配置。"""
        cfg = self._auto_cfg()
        cfg["build_config"] = {"mode": "command",
                               "command": ("./build.sh",)}
        cfg["build_system"] = "custom"
        cfg["project_file"] = None
        return cfg

    def _test_cfg(self, framework="custom", **overrides):
        test = {"framework": framework, "args": [], "executables": [],
                "commands": [], "cwd": str(self.root), "env": {}}
        test.update(overrides)
        return test

    def _test_project_unit(self, build_system="cmake"):
        return {
            "build_system": build_system,
            "project_file": self._project_file(build_system),
            "build_dir": str(self.root / "build-tests"),
            "configure_args": [],
            "build_args": [],
        }

    def _run(self, name, cfg, env=None, jobs=1, dry_run=False):
        return stages.run_stage(name, cfg, {} if env is None else env, jobs,
                                dry_run=dry_run)

    def _stdout(self, func, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = func(*args, **kwargs)
        return result, out.getvalue()


class TestTestEnvironment(unittest.TestCase):
    """测试阶段环境合并遵循平台大小写语义。"""

    def test_windows_test_env_overrides_case_insensitively(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = {
            "root": str(root),
            "build": str(root / "build"),
            "test": {"framework": "custom", "args": [], "executables": [],
                     "commands": [], "cwd": str(root),
                     "env": {"Path": "cfg-path"}},
        }
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=True):
            env = stages.prepare_stage("test", cfg, {"PATH": "base"}, 2)
        self.assertEqual("cfg-path", env["PATH"])
        self.assertNotIn("Path", env)

    def _test_stage_env(self, base_env, framework="custom", test_env=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = {
            "root": str(root),
            "build": str(root / "build"),
            "test": {"framework": framework, "args": [], "executables": [],
                     "commands": [], "cwd": str(root),
                     "env": test_env or {}},
        }
        with mock.patch("cxx_tools.common.host.is_windows",
                        return_value=True):
            return stages.prepare_stage("test", cfg, base_env, 2)

    def test_windows_injected_jobs_reuses_case_variant_key(self):
        """CI-3：注入 JOBS 时复用用户写下的大小写变体键名。"""
        env = self._test_stage_env({"jobs": "8", "PATH": "/bin"})
        self.assertEqual("2", env["jobs"])
        self.assertEqual(["jobs"],
                         [key for key in env if key.casefold() == "jobs"])

    def test_windows_injected_qt_platform_keeps_case_variant(self):
        """CI-3：QTest 的 QT_QPA_PLATFORM 默认值不能产生重复键。"""
        env = self._test_stage_env({"PATH": "/bin"}, framework="qtest",
                                   test_env={"qt_qpa_platform": "minimal"})
        self.assertEqual("minimal", env["qt_qpa_platform"])
        self.assertEqual(["qt_qpa_platform"],
                         [key for key in env
                          if key.casefold() == "qt_qpa_platform"])

    def test_windows_injected_qt_platform_adds_default_when_absent(self):
        env = self._test_stage_env({"PATH": "/bin"}, framework="qtest")
        self.assertEqual("offscreen", env["QT_QPA_PLATFORM"])

class TestStageNames(unittest.TestCase):
    """阶段顺序是 dry-run 与执行循环的单一事实来源。"""

    def test_stage_names_keep_pipeline_order(self):
        self.assertEqual(stages.STAGE_NAMES,
                         ("clean", "configure", "build", "test"))


class TestPlanClean(_StageTestCase):
    """clean 不执行命令，计划恒为空。"""

    def test_plan_is_empty(self):
        self.assertEqual(stages.plan_clean(), [])

    def test_plan_does_not_require_config_keys(self):
        self.assertEqual(stages.plan_clean(), [])


class TestPlanConfigure(_StageTestCase):
    """configure 计划命令（dry-run 展示的对外契约）。"""

    def test_plan_cmake_uses_cmake_with_source_dir(self):
        steps = stages.plan_configure(self._auto_cfg())
        self.assertEqual(steps[0].command, ("cmake", str(self.root)))

    def test_plan_qmake_uses_project_file(self):
        cfg = self._auto_cfg("qmake")
        steps = stages.plan_configure(cfg)
        self.assertEqual(steps[0].command[0], "qmake")
        self.assertEqual(steps[0].command[1], str(self.root / "app.pro"))

    def test_plan_appends_configure_args(self):
        cfg = self._auto_cfg()
        cfg["configure_args"] = ["-DCMAKE_BUILD_TYPE=Release"]
        steps = stages.plan_configure(cfg)
        self.assertEqual(steps[0].command,
                         ("cmake", str(self.root),
                          "-DCMAKE_BUILD_TYPE=Release"))

    def test_plan_includes_test_project_with_own_log_name(self):
        cfg = self._auto_cfg()
        cfg["test_project"] = self._test_project_unit()
        steps = stages.plan_configure(cfg)
        self.assertEqual([step.label for step in steps],
                         ["main:configure", "test_project:configure"])
        self.assertEqual([step.log_name for step in steps],
                         ["configure", "configure-test"])


class TestPlanBuild(_StageTestCase):
    """build 计划命令与并行度参数。"""

    def test_plan_custom_command_uses_configured_argv(self):
        steps = stages.plan_build(self._custom_cfg(), 1)
        self.assertEqual(steps[0].command, ("./build.sh",))
        self.assertEqual(steps[0].cwd, str(self.root))

    def test_plan_cmake_uses_parallel_flag(self):
        cfg = self._auto_cfg()
        steps = stages.plan_build(cfg, 4)
        self.assertEqual(steps[0].command, ("cmake", "--build", ".",
                                            "--parallel", "4"))
        self.assertFalse((self.root / "build").exists())

    def test_plan_cmake_appends_user_arguments(self):
        cfg = self._auto_cfg()
        cfg["build_args"] = ["--", "-j4"]
        steps = stages.plan_build(cfg, 2)
        self.assertEqual(steps[0].command,
                         ("cmake", "--build", ".", "--parallel", "2",
                          "--", "-j4"))
        cfg["build_args"] = ["-j4"]
        steps = stages.plan_build(cfg, 0)
        self.assertEqual(steps[0].command,
                         ("cmake", "--build", ".", "--", "-j4"))

    def test_plan_qmake_uses_make_and_jobs_flag(self):
        cfg = self._auto_cfg("qmake")
        steps = stages.plan_build(cfg, 3)
        self.assertEqual(steps[0].command, ("make", "-j3"))

    def test_plan_includes_test_project_with_own_log_name(self):
        cfg = self._auto_cfg()
        cfg["test_project"] = self._test_project_unit()
        steps = stages.plan_build(cfg, 1)
        self.assertEqual([step.label for step in steps],
                         ["main:build", "test_project:build"])
        self.assertEqual([step.log_name for step in steps],
                         ["build", "build-test"])


class TestPlanTest(_StageTestCase):
    """test 计划命令（dry-run 口径）。"""

    def test_plan_ctest_includes_parallel_and_args(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "ctest", cwd=str(self.root / "build"), args=["-V"])
        steps = stages.plan_test(cfg, 3)
        self.assertEqual(steps[0].command,
                         ("ctest", "--output-on-failure", "--parallel", "3",
                          "-V"))
        self.assertEqual(steps[0].log_name, "test-ctest")

    def test_plan_custom_wraps_each_command(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "custom", commands=[("sh", "-c", "true"), ("sh", "-c", "false")])
        steps = stages.plan_test(cfg, 1)
        self.assertEqual([step.command for step in steps],
                         [("sh", "-c", "true"), ("sh", "-c", "false")])
        self.assertEqual([step.label for step in steps],
                         ["test-1", "test-2"])
        self.assertEqual([step.log_name for step in steps],
                         ["test-1", "test-2"])

    def test_plan_gtest_dry_run_keeps_patterns(self):
        """dry-run 不访问文件系统：可执行文件按模式串显示。"""
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "gtest", executables=["build/missing_*"], args=["--gtest"])
        steps = stages.plan_test(cfg, 1)
        self.assertEqual(steps[0].command,
                         ("build/missing_*", "--gtest"))


class TestSkipReason(_StageTestCase):
    """阶段跳过语义。"""

    def test_skip_reason_only_for_custom_build(self):
        self.assertIsNone(stages.skip_reason("configure", self._auto_cfg()))
        self.assertEqual(
            stages.skip_reason("configure",
                               {"build_config": {"mode": "command"}}),
            "custom build")

    def test_skip_reason_none_when_tests_configured(self):
        self.assertEqual(stages.skip_reason("test", {"test": None}),
                         "no tests configured")
        self.assertEqual(
            stages.skip_reason("test", {"test": {"framework": "none"}}),
            "no tests configured")
        self.assertIsNone(stages.skip_reason(
            "test", {"test": {"framework": "custom", "commands": []}}))

    def test_skip_reason_clean_and_build_never_skip(self):
        cfg = self._auto_cfg()
        self.assertIsNone(stages.skip_reason("clean", cfg))
        self.assertIsNone(stages.skip_reason("build", cfg))


class TestToolsForStage(_StageTestCase):
    """预检只问会执行阶段的、来自 PATH 的外部工具。"""

    def test_tools_clean_is_empty(self):
        self.assertEqual(stages.tools_for_stage("clean", self._auto_cfg()), [])

    def test_tools_configure_returns_build_system_tools(self):
        self.assertEqual(
            stages.tools_for_stage("configure", self._auto_cfg()), ["cmake"])
        cfg = self._auto_cfg("qmake")
        cfg["test_project"] = self._test_project_unit("cmake")
        self.assertEqual(stages.tools_for_stage("configure", cfg),
                         ["qmake", "cmake"])

    def test_tools_build_returns_configured_build_tools(self):
        self.assertEqual(
            stages.tools_for_stage("build", self._auto_cfg()), ["cmake"])
        custom = self._custom_cfg()
        custom["build_config"]["command"] = ("make", "all")
        self.assertEqual(stages.tools_for_stage("build", custom), ["make"])
        custom["build_config"]["command"] = ("./build.sh",)
        self.assertEqual(stages.tools_for_stage("build", custom), [])

    def test_tools_test_returns_driver_for_each_framework(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg("ctest")
        self.assertEqual(stages.tools_for_stage("test", cfg), ["ctest"])
        cfg["test"] = self._test_cfg("gtest", executables=["build/app"])
        self.assertEqual(stages.tools_for_stage("test", cfg), [])
        cfg["test"] = self._test_cfg(
            "custom", commands=[("make", "check"), ("./tests/run",)])
        self.assertEqual(stages.tools_for_stage("test", cfg), ["make"])


class TestPrepareStage(_StageTestCase):
    """执行前准备：运行期前提与环境变量。"""

    def test_prepare_build_requires_build_dir_in_auto_mode(self):
        with self.assertRaises(StageError):
            stages.prepare_stage("build", self._auto_cfg(), {}, 1)

    def test_prepare_build_passes_when_build_dir_exists(self):
        cfg = self._auto_cfg()
        os.makedirs(cfg["build"])
        env = {"A": "b"}
        self.assertIs(stages.prepare_stage("build", cfg, env, 1), env)

    def test_prepare_build_custom_mode_does_not_require_build_dir(self):
        env = {"A": "b"}
        self.assertIs(
            stages.prepare_stage("build", self._custom_cfg(), env, 1), env)

    def test_prepare_test_missing_cwd_raises(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "custom", commands=[["true"]], cwd=str(self.root / "missing"))
        with self.assertRaises(StageError):
            stages.prepare_stage("test", cfg, {}, 1)

    def test_prepare_test_sets_offscreen_platform_for_qtest(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg("qtest", env={"A": "b"})
        env = stages.prepare_stage("test", cfg, {}, 2)
        self.assertEqual(env["QT_QPA_PLATFORM"], "offscreen")
        self.assertEqual(env["A"], "b")
        self.assertEqual(env["JOBS"], "2")

    def test_prepare_test_env_overrides_offscreen_platform(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "qtest", env={"QT_QPA_PLATFORM": "minimal"})
        env = stages.prepare_stage("test", cfg, {}, 1)
        self.assertEqual(env["QT_QPA_PLATFORM"], "minimal")

    def test_prepare_configure_and_clean_keep_env_unchanged(self):
        env = {"A": "b"}
        cfg = self._auto_cfg()
        self.assertIs(stages.prepare_stage("configure", cfg, env, 1), env)
        self.assertIs(stages.prepare_stage("clean", cfg, env, 1), env)


class TestDescribeStage(_StageTestCase):
    """dry-run 行由同一份计划生成。"""

    def test_describe_clean_reports_nothing_when_no_targets(self):
        cfg = {"root": str(self.root), "clean_targets": []}
        self.assertEqual(stages.describe_stage("clean", cfg, 1),
                         ["clean: nothing"])

    def test_describe_clean_lists_relative_targets(self):
        cfg = {"root": str(self.root),
               "clean_targets": [str(self.root / "build"),
                                 str(self.root / "logs")]}
        self.assertEqual(stages.describe_stage("clean", cfg, 1),
                         ["clean: build, logs"])

    def test_describe_notes_non_root_working_directory(self):
        lines = stages.describe_stage("build", self._auto_cfg(), 2)
        self.assertEqual(lines,
                         ["main:build: cmake --build . --parallel 2 "
                          "(cwd=build)"])

    def test_describe_gtest_keeps_pattern(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "gtest", executables=["build/missing_*"])
        lines = stages.describe_stage("test", cfg, 1)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("test-1: "))
        self.assertIn("build/missing_*", lines[0])


class TestExecuteClean(_StageTestCase):
    """clean 执行：删除目标、缺失容忍、失败返回 False。"""

    def test_run_stage_removes_directory_and_file(self):
        target_dir = self.root / "build"
        target_dir.mkdir()
        target_file = self.root / "artifact.txt"
        target_file.write_text("x\n", encoding="utf-8")
        cfg = {"root": str(self.root),
               "clean_targets": [str(target_dir), str(target_file)]}
        self.assertTrue(self._run("clean", cfg))
        self.assertFalse(target_dir.exists())
        self.assertFalse(target_file.exists())

    def test_run_stage_missing_target_is_ok(self):
        cfg = {"root": str(self.root),
               "clean_targets": [str(self.root / "missing")]}
        self.assertTrue(self._run("clean", cfg))

    def test_run_stage_empty_targets_returns_true(self):
        cfg = {"root": str(self.root), "clean_targets": []}
        ok, output = self._stdout(self._run, "clean", cfg)
        self.assertTrue(ok)
        self.assertIn("[clean] nothing to remove", output)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_run_stage_removes_symlink(self):
        target = self.root / "link"
        os.symlink(str(self.root / "missing"), str(target))
        cfg = {"root": str(self.root), "clean_targets": [str(target)]}
        self.assertTrue(self._run("clean", cfg))
        self.assertFalse(os.path.lexists(str(target)))

    def test_run_stage_removal_failure_returns_false(self):
        target = self.root / "build"
        target.mkdir()
        cfg = {"root": str(self.root), "clean_targets": [str(target)]}
        with mock.patch("shutil.rmtree", side_effect=OSError("denied")):
            ok, output = self._stdout(self._run, "clean", cfg)
        self.assertFalse(ok)
        self.assertIn("[clean] cannot remove", output)

    def test_run_stage_expands_glob_after_config_load(self):
        """CI-2：加载后才生成的文件（门禁产物）也必须被 clean 清理。"""
        artifacts = self.root / "artifacts"
        artifacts.mkdir()
        pattern = str(artifacts / "*.log")
        cfg = {"root": str(self.root), "clean_targets": [pattern]}
        generated = artifacts / "generated.log"
        generated.write_text("generated\n", encoding="utf-8")
        ok, output = self._stdout(self._run, "clean", cfg)
        self.assertTrue(ok)
        self.assertFalse(generated.exists())
        self.assertIn("[clean] removed {0}".format(
            os.path.join("artifacts", "generated.log")), output)

    def test_run_stage_glob_without_matches_is_skipped(self):
        cfg = {"root": str(self.root),
               "clean_targets": [str(self.root / "artifacts" / "*.log")]}
        ok, output = self._stdout(self._run, "clean", cfg)
        self.assertTrue(ok)
        self.assertIn("[clean] skip {0} (no matches)".format(
            os.path.join("artifacts", "*.log")), output)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_run_stage_removes_symlinks_given_direct_config(self):
        """执行器层行为：直接给定两个同目标链接时都要删除。

        注意：本用例直接构造 cfg，绕过了加载期去重，**不是 CI-5 的回归
        证据**；CI-5 由
        :meth:`test_loaded_config_clean_removes_all_symlinks_sharing_one_realpath`
        覆盖。
        """
        target = self.root / "build"
        target.mkdir()
        link_a = self.root / "linkA"
        link_b = self.root / "linkB"
        os.symlink(str(target), str(link_a))
        os.symlink(str(target), str(link_b))
        cfg = {"root": str(self.root),
               "clean_targets": [str(link_a), str(link_b)]}
        self.assertTrue(self._run("clean", cfg))
        self.assertFalse(os.path.lexists(str(link_a)))
        self.assertFalse(os.path.lexists(str(link_b)))

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_loaded_config_clean_removes_all_symlinks_sharing_one_realpath(self):
        """CI-5 回归：经真实配置加载（加载期去重）后，同目标链接都要删。

        旧实现按 realpath 做加载期去重，两个指向 build 目录的符号链接只会
        留下一个；本用例因此必须经由 ``load_config`` 构造，直接拼 cfg 无法
        覆盖加载期逻辑。
        """
        source = self.root / "src"
        source.mkdir()
        (source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.12)\nproject(x CXX)\n",
            encoding="utf-8")
        build = self.root / "build" / "ci"
        build.mkdir(parents=True)
        link_a = self.root / "linkA"
        link_b = self.root / "linkB"
        os.symlink(str(build), str(link_a))
        os.symlink(str(build), str(link_b))
        config_path = self.root / "ci.toml"
        config_path.write_text(
            'source_dir = "src"\nbuild_dir = "build/ci"\n'
            'clean_paths = ["linkA", "linkB"]\n'
            '[test]\nframework = "none"\n', encoding="utf-8")
        cfg = config.load_config(str(config_path))
        # 加载期不能按 realpath 丢掉第二个链接。
        self.assertIn(str(link_a), cfg["clean_targets"])
        self.assertIn(str(link_b), cfg["clean_targets"])
        self.assertTrue(self._run("clean", cfg))
        self.assertFalse(os.path.lexists(str(link_a)))
        self.assertFalse(os.path.lexists(str(link_b)))


class TestExecuteConfigure(_StageTestCase):
    """configure 执行：逐单元建目录、失败中止。"""

    def test_run_stage_creates_build_dir_before_running(self):
        cfg = self._auto_cfg()
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertTrue(self._run("configure", cfg))
        self.assertTrue((self.root / "build").is_dir())
        self.assertEqual(len(stub.calls), 1)

    def test_run_stage_reports_build_dir_creation_failure(self):
        cfg = self._auto_cfg()
        with mock.patch("os.makedirs", side_effect=OSError("denied")):
            with self.assertRaises(StageError) as caught:
                self._run("configure", cfg)
        self.assertIn("cannot create build dir", str(caught.exception))

    def test_run_stage_returns_false_when_step_fails(self):
        cfg = self._auto_cfg()
        stub = StubCommand(False)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertFalse(self._run("configure", cfg))

    def test_run_stage_reuses_existing_build_dir(self):
        cfg = self._auto_cfg()
        os.makedirs(cfg["build"])
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertTrue(self._run("configure", cfg))
        self.assertEqual(len(stub.calls), 1)

    def test_run_stage_tolerates_build_dir_created_concurrently(self):
        """目录在校验之后、创建之前被并发建好时不能误报"建目录失败"。"""
        cfg = self._auto_cfg()
        os.makedirs(cfg["build"])
        real_makedirs = os.makedirs

        def racing_makedirs(path, *args, **kwargs):
            # 模拟"检查时不存在、真正 mkdir 时已被别人建好"：不带
            # exist_ok 的旧调用会收到 FileExistsError。
            if not kwargs.get("exist_ok"):
                raise FileExistsError(17, "File exists", str(path))
            return real_makedirs(path, *args, **kwargs)

        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.os.makedirs",
                        side_effect=racing_makedirs), \
                mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertTrue(self._run("configure", cfg))
        self.assertEqual(len(stub.calls), 1)

    def test_run_stage_stops_after_first_failed_unit(self):
        cfg = self._auto_cfg()
        cfg["test_project"] = self._test_project_unit()
        stub = StubCommand(False)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertFalse(self._run("configure", cfg))
        self.assertEqual(len(stub.calls), 1)


class TestExecuteBuild(_StageTestCase):
    """build 执行：运行期前提、stop-on-first-failure、日志参数。"""

    def test_run_stage_custom_mode_runs_step(self):
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertTrue(self._run("build", self._custom_cfg()))
        self.assertTrue(stub.calls)

    def test_run_stage_requires_build_dir_in_auto_mode(self):
        cfg = self._auto_cfg()
        with self.assertRaises(StageError) as caught:
            self._run("build", cfg)
        self.assertIn("run configure first", str(caught.exception))

    def test_run_stage_passes_log_name_and_stage_prefix(self):
        cfg = self._auto_cfg()
        os.makedirs(cfg["build"])
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertTrue(self._run("build", cfg, env={"A": "b"}, jobs=2))
        args, kwargs = stub.calls[0]
        self.assertEqual(args[3], "build")
        self.assertEqual(kwargs["log_name"], "build")
        self.assertEqual(kwargs["log_dir"], cfg["output"]["dir"])
        self.assertEqual(kwargs["mode"], "all")

    def test_run_stage_stops_on_first_failure(self):
        cfg = self._auto_cfg()
        cfg["test_project"] = self._test_project_unit()
        os.makedirs(cfg["build"])
        os.makedirs(cfg["test_project"]["build_dir"])
        runner = mock.Mock(side_effect=[False, True])
        with mock.patch("cxx_tools.ci.stages.run_command", runner):
            self.assertFalse(self._run("build", cfg))
        self.assertEqual(runner.call_count, 1)

    def test_run_stage_runs_all_units(self):
        cfg = self._auto_cfg()
        cfg["test_project"] = self._test_project_unit()
        os.makedirs(cfg["build"])
        os.makedirs(cfg["test_project"]["build_dir"])
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertTrue(self._run("build", cfg))
        self.assertEqual(len(stub.calls), 2)


class TestExecuteTest(_StageTestCase):
    """test 执行：环境准备、严格展开产物、失败不中止其余用例。"""

    def test_run_stage_gtest_missing_binary_raises(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "gtest", executables=["build/missing_*"])
        with self.assertRaises(StageError) as caught:
            self._run("test", cfg)
        self.assertIn("matched no file", str(caught.exception))

    def test_run_stage_prepares_env_for_commands(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "custom", commands=[("sh", "-c", "true")], env={"A": "b"})
        stub = StubCommand(True)
        with mock.patch("cxx_tools.ci.stages.run_command", stub):
            self.assertTrue(self._run("test", cfg, jobs=5))
        args, _kwargs = stub.calls[0]
        self.assertEqual(args[2]["JOBS"], "5")
        self.assertEqual(args[2]["A"], "b")
        self.assertEqual(args[3], "test")

    def test_run_stage_errors_when_test_cwd_missing(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "custom", commands=[("sh", "-c", "true")],
            cwd=str(self.root / "missing"))
        with self.assertRaises(StageError) as caught:
            self._run("test", cfg)
        self.assertIn("test cwd does not exist", str(caught.exception))

    def test_run_stage_keeps_running_after_failed_case(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(
            "custom", commands=[("sh", "-c", "a"), ("sh", "-c", "b"),
                                ("sh", "-c", "c")])
        runner = mock.Mock(side_effect=[False, True, False])
        with mock.patch("cxx_tools.ci.stages.run_command", runner):
            ok, output = self._stdout(self._run, "test", cfg)
        self.assertFalse(ok)
        self.assertEqual(runner.call_count, 3)
        self.assertIn("[test] 2 command(s) failed:", output)
        self.assertIn("test-1", output)
        self.assertIn("test-3", output)


class TestRunStageDryRun(_StageTestCase):
    """dry-run 只显示计划，不执行、不建目录、不删除。"""

    def test_dry_run_build_prints_plan_without_side_effects(self):
        cfg = self._auto_cfg()
        ok, output = self._stdout(self._run, "build", cfg, jobs=2,
                                  dry_run=True)
        self.assertTrue(ok)
        self.assertIn("[dry-run] main:build: cmake --build . --parallel 2",
                      output)
        self.assertFalse((self.root / "build").exists())

    def test_dry_run_clean_prints_targets_without_removing(self):
        target = self.root / "build"
        target.mkdir()
        cfg = {"root": str(self.root), "clean_targets": [str(target)]}
        ok, output = self._stdout(self._run, "clean", cfg, dry_run=True)
        self.assertTrue(ok)
        self.assertIn("[dry-run] clean: build", output)
        self.assertTrue(target.is_dir())

    def test_dry_run_clean_shows_glob_pattern_and_match_count(self):
        """CI-2：dry-run 显示模式串+当前匹配数，而不是冻结的列表。"""
        artifacts = self.root / "artifacts"
        artifacts.mkdir()
        (artifacts / "generated.log").write_text("x\n", encoding="utf-8")
        cfg = {"root": str(self.root),
               "clean_targets": [str(artifacts / "*.log")]}
        ok, output = self._stdout(self._run, "clean", cfg, dry_run=True)
        self.assertTrue(ok)
        self.assertIn("[dry-run] clean: {0} (1 match)".format(
            os.path.join("artifacts", "*.log")), output)
        self.assertTrue((artifacts / "generated.log").is_file())

    def test_dry_run_does_not_run_commands(self):
        cfg = self._auto_cfg()
        with mock.patch("cxx_tools.ci.stages.run_command",
                        side_effect=AssertionError("must not run")):
            ok, output = self._stdout(self._run, "configure", cfg,
                                      dry_run=True)
        self.assertTrue(ok)
        self.assertIn("[dry-run] main:configure: cmake", output)


class TestRunStageDispatch(_StageTestCase):
    """执行器拒绝未知阶段名。"""

    def test_unknown_stage_raises_value_error(self):
        with self.assertRaises(ValueError):
            self._run("bogus", self._auto_cfg())
        with self.assertRaises(ValueError):
            stages.describe_stage("bogus", self._auto_cfg(), 1)


class TestCleanPreservesLogDir(_StageTestCase):
    """CI2-5：clean 不删除位于清理目标内的本次运行日志目录。"""

    def _clean_cfg(self, log_inside=True):
        cfg = self._auto_cfg()
        build = self.root / "build"
        cfg["clean_targets"] = [str(build)]
        cfg["output"] = {
            "build": "all", "test": "all",
            "dir": str(build / "logs" if log_inside
                       else self.root / "ci-logs"),
        }
        return cfg

    def test_clean_keeps_log_dir_inside_build_dir(self):
        build = self.root / "build"
        log = build / "logs" / "gate" / "gate-01.log"
        log.parent.mkdir(parents=True)
        log.write_text("gate", encoding="utf-8")
        (build / "obj.o").write_text("x", encoding="utf-8")
        ok, out = self._stdout(self._run, "clean", self._clean_cfg(True))
        self.assertTrue(ok)
        self.assertTrue(log.is_file())
        self.assertFalse((build / "obj.o").exists())
        self.assertIn("kept log dir", out)

    def test_clean_removes_build_dir_without_nested_log_dir(self):
        build = self.root / "build"
        build.mkdir()
        (build / "obj.o").write_text("x", encoding="utf-8")
        ok, _out = self._stdout(self._run, "clean", self._clean_cfg(False))
        self.assertTrue(ok)
        self.assertFalse(build.exists())

    def test_clean_warns_when_log_dir_equals_clean_target(self):
        build = self.root / "build"
        (build / "logs").mkdir(parents=True)
        (build / "logs" / "x.log").write_text("x", encoding="utf-8")
        cfg = self._clean_cfg(True)
        cfg["output"]["dir"] = str(build)
        ok, out = self._stdout(self._run, "clean", cfg)
        self.assertTrue(ok)
        self.assertFalse(build.exists())
        self.assertIn("output.dir equals", out)

    def test_dry_run_notes_kept_log_dir(self):
        build = self.root / "build"
        (build / "logs").mkdir(parents=True)
        ok, out = self._stdout(self._run, "clean", self._clean_cfg(True),
                               dry_run=True)
        self.assertTrue(ok)
        self.assertIn("kept log dir", out)
        self.assertTrue(build.exists())


if __name__ == "__main__":
    unittest.main()


class TestMultiConfigCommands(_StageTestCase):
    """CI3-1/CI3-2：多配置生成器的命令级回归（伪造 CMakeCache.txt）。

    复核者把这四处修复回退后整套测试仍全绿；这些用例直接断言 plan_* 产出的
    argv，回退修复点时必须变红。
    """

    def _multi_config_cfg(self, **overrides):
        cfg = self._auto_cfg()
        build_dir = Path(cfg["build"])
        build_dir.mkdir(parents=True, exist_ok=True)
        (build_dir / "CMakeCache.txt").write_text(
            "CMAKE_GENERATOR:INTERNAL=Visual Studio 18 2026\n"
            "CMAKE_CONFIGURATION_TYPES:INTERNAL=Debug;Release\n",
            encoding="utf-8")
        cfg["test"] = self._test_cfg(framework="ctest", cwd=str(build_dir))
        cfg.update(overrides)
        return cfg

    def _single_config_cfg(self, **overrides):
        """单配置生成器（Ninja/Unix Makefiles）的缓存。"""
        cfg = self._auto_cfg()
        build_dir = Path(cfg["build"])
        build_dir.mkdir(parents=True, exist_ok=True)
        (build_dir / "CMakeCache.txt").write_text(
            "CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
        cfg["test"] = self._test_cfg(framework="ctest", cwd=str(build_dir))
        cfg.update(overrides)
        return cfg

    def test_ctest_gets_dash_c_for_multi_config_generator(self):
        cfg = self._multi_config_cfg()
        steps = stages.plan_test(cfg, 4)
        command = list(steps[0].command)
        self.assertIn("-C", command)
        self.assertEqual("Debug", command[command.index("-C") + 1])
        # jobs 仍作用于 ctest 并行度。
        self.assertIn("--parallel", command)

    def test_ctest_uses_build_args_config(self):
        cfg = self._multi_config_cfg(build_args=["--config", "Release"])
        command = list(stages.plan_test(cfg, 4)[0].command)
        self.assertEqual("Release", command[command.index("-C") + 1])

    def test_ctest_does_not_duplicate_user_config(self):
        cfg = self._multi_config_cfg()
        cfg["test"]["args"] = ["-C", "Release"]
        command = list(stages.plan_test(cfg, 4)[0].command)
        self.assertEqual(1, command.count("-C"))
        self.assertEqual(["-C", "Release"], command[-2:])

    def test_build_gets_config_for_multi_config_generator(self):
        cfg = self._multi_config_cfg()
        command = list(stages.plan_build(cfg, 4)[0].command)
        self.assertIn("--config", command)
        self.assertEqual("Debug", command[command.index("--config") + 1])

    def test_build_args_config_moves_before_double_dash(self):
        cfg = self._multi_config_cfg(
            build_args=["--config", "Release", "--", "-j4"])
        command = list(stages.plan_build(cfg, 4)[0].command)
        self.assertEqual("Release", command[command.index("--config") + 1])
        # --config 必须在 "--" 之前（否则透传给 MSBuild → MSB1001）。
        self.assertLess(command.index("--config"), command.index("--"))
        after = command[command.index("--"):]
        self.assertNotIn("--config", after)
        self.assertIn("-j4", after)

    def test_single_config_generator_has_no_config_flags(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(framework="ctest", cwd=cfg["build"])
        build = list(stages.plan_build(cfg, 4)[0].command)
        self.assertNotIn("--config", build)
        ctest = list(stages.plan_test(cfg, 4)[0].command)
        self.assertNotIn("-C", ctest)

    def test_configure_appends_explicit_build_type(self):
        """单配置生成器：显式 [build].config 仍落到 CMAKE_BUILD_TYPE。"""
        cfg = self._single_config_cfg()
        cfg["build_config"] = {"mode": "auto", "config": "Release",
                               "config_explicit": True}
        command = list(stages.plan_configure(cfg)[0].command)
        self.assertIn("-DCMAKE_BUILD_TYPE=Release", command)

    def test_configure_skips_build_type_for_multi_config_generator(self):
        """多配置生成器（缓存已判定）：configure 不塞 CMAKE_BUILD_TYPE。

        配置名只通过 build 的 ``--config`` 与 ctest 的 ``-C`` 生效；再追加
        ``-DCMAKE_BUILD_TYPE`` 会触发 CMake 的 "Manually-specified variables
        were not used by the project" 警告。
        """
        cfg = self._multi_config_cfg()
        cfg["build_config"] = {"mode": "auto", "config": "Release",
                               "config_explicit": True}
        command = list(stages.plan_configure(cfg)[0].command)
        self.assertNotIn("-DCMAKE_BUILD_TYPE=Release", command)
        for arg in command:
            self.assertFalse(arg.startswith("-DCMAKE_BUILD_TYPE="), command)
        build = list(stages.plan_build(cfg, 4)[0].command)
        self.assertEqual("Release", build[build.index("--config") + 1])
        ctest = list(stages.plan_test(cfg, 4)[0].command)
        self.assertEqual("Release", ctest[ctest.index("-C") + 1])

    def test_configure_skips_build_type_for_explicit_multi_config_generator(self):
        """未 configure 过（无缓存）但显式 ``-G Ninja Multi-Config``：同样跳过。"""
        cfg = self._auto_cfg()
        build_dir = Path(cfg["build"])
        build_dir.mkdir(parents=True, exist_ok=True)
        cfg["configure_args"] = ["-G", "Ninja Multi-Config"]
        cfg["test"] = self._test_cfg(framework="ctest", cwd=str(build_dir))
        cfg["build_config"] = {"mode": "auto", "config": "Release",
                               "config_explicit": True}
        command = list(stages.plan_configure(cfg)[0].command)
        for arg in command:
            self.assertFalse(arg.startswith("-DCMAKE_BUILD_TYPE="), command)
        build = list(stages.plan_build(cfg, 4)[0].command)
        self.assertEqual("Release", build[build.index("--config") + 1])
        ctest = list(stages.plan_test(cfg, 4)[0].command)
        self.assertEqual("Release", ctest[ctest.index("-C") + 1])

    def test_configure_does_not_override_user_build_type(self):
        cfg = self._single_config_cfg()
        cfg["build_config"] = {"mode": "auto", "config": "Release",
                               "config_explicit": True}
        cfg["configure_args"] = ["-DCMAKE_BUILD_TYPE=Debug"]
        command = list(stages.plan_configure(cfg)[0].command)
        self.assertNotIn("-DCMAKE_BUILD_TYPE=Release", command)
        self.assertIn("-DCMAKE_BUILD_TYPE=Debug", command)


class TestCtestParallelCompatibility(_StageTestCase):
    """ctest ``--parallel``：始终传显式 level，兼容所有受支持的 CMake 版本。

    ``--parallel`` 别名早于 CMake 3.0（3.0–4.2 的 release notes 无新增记录，
    3.29 只是允许 ``<level>`` 省略/为 0），项目最低的 3.12 足够；但不能退化成
    ``-j``/``--parallel`` 不带 level 的写法（那才是 3.29+ 语义）。
    """

    def test_ctest_parallel_always_has_explicit_level(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(framework="ctest", cwd=cfg["build"])
        command = list(stages.plan_test(cfg, 3)[0].command)
        self.assertIn("--parallel", command)
        self.assertEqual("3", command[command.index("--parallel") + 1])
        self.assertNotIn("-j", command)

    def test_ctest_without_jobs_has_no_parallel_flag(self):
        cfg = self._auto_cfg()
        cfg["test"] = self._test_cfg(framework="ctest", cwd=cfg["build"])
        command = list(stages.plan_test(cfg, 0)[0].command)
        self.assertNotIn("--parallel", command)
        self.assertNotIn("-j", command)


class TestNMakeCommands(_StageTestCase):
    """CI3-3：NMake 生成器不追加 ``--parallel``；jobs 仍作用于 ctest。"""

    def _cfg_with_generator(self, cache_line=None, configure_args=()):
        cfg = self._auto_cfg()
        build_dir = Path(cfg["build"])
        build_dir.mkdir(parents=True, exist_ok=True)
        if cache_line is not None:
            (build_dir / "CMakeCache.txt").write_text(
                cache_line, encoding="utf-8")
        cfg["configure_args"] = list(configure_args)
        cfg["test"] = self._test_cfg(framework="ctest", cwd=str(build_dir))
        return cfg

    def test_nmake_cache_build_has_no_parallel(self):
        cfg = self._cfg_with_generator(
            "CMAKE_GENERATOR:INTERNAL=NMake Makefiles\n")
        command = list(stages.plan_build(cfg, 4)[0].command)
        self.assertNotIn("--parallel", command)
        self.assertEqual(["cmake", "--build", "."], command[:3])

    def test_nmake_from_configure_args_build_has_no_parallel(self):
        cfg = self._cfg_with_generator(
            configure_args=["-G", "NMake Makefiles"])
        command = list(stages.plan_build(cfg, 4)[0].command)
        self.assertNotIn("--parallel", command)

    def test_nmake_jobs_still_apply_to_ctest(self):
        cfg = self._cfg_with_generator(
            "CMAKE_GENERATOR:INTERNAL=NMake Makefiles\n")
        command = list(stages.plan_test(cfg, 4)[0].command)
        self.assertIn("--parallel", command)
        self.assertEqual("4", command[command.index("--parallel") + 1])
        self.assertNotIn("-C", command)

    def test_non_nmake_build_keeps_parallel(self):
        cfg = self._cfg_with_generator(
            "CMAKE_GENERATOR:INTERNAL=Ninja\n")
        command = list(stages.plan_build(cfg, 4)[0].command)
        self.assertIn("--parallel", command)


class TestCleanInvalidatesGeneratorCache(_StageTestCase):
    """C1/P-C1：clean 会删除的构建目录里的旧缓存不能当生成器依据。

    真实流水线先 clean（默认删除 build 目录）再 configure，执行期的
    ``plan_*`` 读不到旧缓存；``--dry-run``/``--check-config`` 在 clean 之前
    运行，若照读旧缓存，计划里的 configure/build/test 命令就会与真实执行
    不一致。
    """

    def _cfg_with_multi_config_cache(self, clean_targets=None):
        cfg = self._auto_cfg()
        build_dir = Path(cfg["build"])
        build_dir.mkdir(parents=True, exist_ok=True)
        (build_dir / "CMakeCache.txt").write_text(
            "CMAKE_GENERATOR:INTERNAL=Visual Studio 18 2026\n"
            "CMAKE_CONFIGURATION_TYPES:INTERNAL=Debug;Release\n",
            encoding="utf-8")
        cfg["test"] = self._test_cfg(framework="ctest", cwd=str(build_dir))
        cfg["clean_targets"] = (
            [str(build_dir)] if clean_targets is None else clean_targets)
        cfg["build_config"] = {"mode": "auto", "config": "Release",
                               "config_explicit": True}
        return cfg

    def test_clean_target_build_dir_invalidates_cache(self):
        """clean 覆盖构建目录（含祖先）时缓存失效；不覆盖时仍有效。"""
        cfg = self._cfg_with_multi_config_cache()
        self.assertTrue(stages._clean_invalidates_cache(cfg, cfg["build"]))
        cfg["clean_targets"] = [str(self.root / "ci-logs")]
        self.assertFalse(stages._clean_invalidates_cache(cfg, cfg["build"]))
        self.assertFalse(stages._clean_invalidates_cache(cfg, None))

    def test_dry_run_configure_ignores_cache_clean_will_delete(self):
        """dry-run 不再用旧多配置缓存跳过 CMAKE_BUILD_TYPE。"""
        cfg = self._cfg_with_multi_config_cache()
        line = stages.describe_stage("configure", cfg, 4)[0]
        self.assertIn("-DCMAKE_BUILD_TYPE=Release", line)

    def test_dry_run_build_and_test_ignore_cache_clean_will_delete(self):
        """dry-run 的 build/test 不出现旧缓存决定的 --config/-C。"""
        cfg = self._cfg_with_multi_config_cache()
        self.assertNotIn("--config",
                         stages.describe_stage("build", cfg, 4)[0])
        self.assertNotIn("-C", stages.describe_stage("test", cfg, 4)[0])

    def test_dry_run_keeps_cache_when_clean_does_not_delete_build(self):
        """clean 不删构建目录时，缓存仍是有效的兜底来源（回归）。"""
        cfg = self._cfg_with_multi_config_cache(
            clean_targets=[str(self.root / "ci-logs")])
        self.assertIn("--config",
                      stages.describe_stage("build", cfg, 4)[0])
        self.assertIn("-C", stages.describe_stage("test", cfg, 4)[0])

    def test_explicit_generator_not_overridden_by_stale_cache(self):
        """P-C1：显式 ``-G Ninja`` 优先，旧缓存的多配置类型不得覆盖它。"""
        cfg = self._cfg_with_multi_config_cache()
        cfg["configure_args"] = ["-G", "Ninja"]
        self.assertIn("-DCMAKE_BUILD_TYPE=Release",
                      stages.describe_stage("configure", cfg, 4)[0])
        self.assertNotIn("--config",
                         stages.describe_stage("build", cfg, 4)[0])
        self.assertNotIn("-C", stages.describe_stage("test", cfg, 4)[0])
        # 真实执行侧（缓存仍在）也以显式 -G 为准：单配置行为。
        self.assertNotIn("--config", list(stages.plan_build(cfg, 4)[0].command))
        self.assertNotIn("-C", list(stages.plan_test(cfg, 4)[0].command))

    def test_dry_run_configure_matches_execution_after_clean(self):
        """dry-run 的 configure 计划与"clean 已删缓存"后的执行计划一致。"""
        cfg = self._cfg_with_multi_config_cache()
        lines = stages.describe_stage("configure", cfg, 4)
        # 真实执行顺序：clean 删除 build，configure 阶段读不到旧缓存。
        os.remove(str(Path(cfg["build"]) / "CMakeCache.txt"))
        command = stages.plan_configure(cfg)[0].command
        self.assertEqual(
            "main:configure: {0} (cwd=build)".format(
                stages.display_command(command)),
            lines[0])

