# -*- coding: utf-8 -*-
"""ci 完整流水线的集成测试（外部工具用 tests/support 假工具）。"""

from pathlib import Path
import contextlib
import io as io_module
import os
import tempfile
import unittest


from cxx_tools.ci.cli import main
from tests.support.ci.fakes import FakeTool


def _run(config, extra=None):
    """在进程内跑一次流水线，返回 (退出码, stdout)。"""
    out = io_module.StringIO()
    argv = ["-c", str(config)]
    if extra:
        argv.extend(extra)
    with contextlib.redirect_stdout(out):
        code = main(argv)
    return code, out.getvalue()


class TestCiPipeline(unittest.TestCase):
    """clean/configure/build/test 复合流程可走通，失败路径退出码正确。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.build_tool = FakeTool(
            str(self.root), name="fake-build",
            create_file=str(self.root / "built.txt"),
            create_text="built\n", env_name="JOBS")

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, text):
        path = self.root / name
        if not path.parent.is_dir():
            os.makedirs(str(path.parent))
        path.write_text(text, encoding="utf-8")
        return path

    def _config(self, extra=""):
        return self._write("ci.toml",
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "custom"\ncommands = [["{1}"]\n]\n'
            '{2}'.format(self.build_tool.config_path, self.build_tool.config_path, extra))

    def test_pipeline_happy_path_runs_build_and_test(self):
        code, _output = _run(self._config())
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "built.txt").is_file())
        self.assertTrue((self.root / "ci-logs" / "build.log").is_file())

    def test_build_failure_returns_one(self):
        failing = FakeTool(str(self.root), name="fake-fail", exit_code=1)
        config = self._write("ci.toml",
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(failing.config_path))
        code, _output = _run(config)
        self.assertEqual(code, 1)

    def test_test_failure_returns_one(self):
        failing = FakeTool(str(self.root), name="fake-test", exit_code=1)
        config = self._write("ci.toml",
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "custom"\ncommands = [["{1}"]]\n'.format(
                self.build_tool.config_path, failing.config_path))
        code, _output = _run(config)
        self.assertEqual(code, 1)

    def test_check_config_does_not_create_artifacts(self):
        config = self._config()
        code, _output = _run(config, ["--check-config"])
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "built.txt").exists())
        self.assertFalse((self.root / "ci-logs").exists())

    def test_dry_run_does_not_create_artifacts(self):
        code, _output = _run(self._config(), ["--dry-run"])
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "built.txt").exists())
        self.assertFalse((self.root / "ci-logs").exists())

    def test_script_path_with_spaces_runs(self):
        scripts = self.root / "scripts dir"
        scripts.mkdir()
        script = FakeTool(str(scripts), name="run me",
                          create_file=str(self.root / "script-ran.txt"))
        config = self._write("ci.toml",
            '[build]\nmode = "script"\nscript = "scripts dir/{0}"\n'
            '[test]\nframework = "none"\n'.format(
                os.path.basename(script.path)))
        code, _output = _run(config)
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "script-ran.txt").is_file())

    def test_jobs_are_passed_to_stage_environment(self):
        config = self._write(
            "ci.toml",
            'jobs = 2\n[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(
                self.build_tool.config_path))
        code, _output = _run(config)
        self.assertEqual(code, 0)
        env_file = Path(self.build_tool.calls_path + ".env")
        self.assertTrue(env_file.is_file())
        self.assertIn("JOBS=2", env_file.read_text(encoding="utf-8"))

    def test_missing_configure_tool_is_config_error_before_clean(self):
        self._write("app.pro", "SOURCES += main.cpp\n")
        build_dir = self.root / "build" / "ci"
        build_dir.mkdir(parents=True)
        marker = build_dir / "sentinel"
        marker.write_text("keep\n", encoding="utf-8")
        config = self._write("ci.toml",
            'project_file = "app.pro"\nbuild_dir = "build/ci"\n'
            '[tools]\nqmake = "definitely-missing-qmake"\n'
            '[test]\nframework = "none"\n')
        code, _output = _run(config)
        self.assertEqual(code, 2)
        self.assertTrue(marker.is_file())

    def _install_bare_tool(self, directory, name):
        """在 ``directory`` 生成名为 ``name`` 的可执行假工具（跨平台）。"""
        tool_dir = self.root / directory
        tool_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            path = tool_dir / (name + ".cmd")
            path.write_text("@echo off\r\nexit /b 0\r\n",
                            encoding="utf-8", newline="")
            return path
        path = tool_dir / name
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def test_tools_found_through_env_path_run_pipeline(self):
        """CI-1：只在 [env] PATH 里的裸命令名工具能通过预检并真实执行。"""
        self._write("CMakeLists.txt",
                    "cmake_minimum_required(VERSION 3.12)\nproject(x CXX)\n")
        self._install_bare_tool("toolbin", "fake-cmake")
        # [env] PATH 只含假工具目录时，默认 make 探测会退到 nmake 并触发
        # CI3-4 的 NMake/VS 预检；显式配置 make 为同目录假工具，聚焦 CI-1。
        self._install_bare_tool("toolbin", "fake-make")
        config = self._write("ci.toml",
            '[env]\nPATH = "{0}"\n[tools]\ncmake = "fake-cmake"\n'
            'make = "fake-make"\n'
            '[test]\nframework = "none"\n'.format(
                str(self.root / "toolbin").replace("\\", "/")))
        code, _output = _run(config)
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "build" / "ci").is_dir())

    def test_env_path_hiding_tools_is_config_error(self):
        """CI-1：[env] PATH 屏蔽了工具时 --check-config 必须失败（不能假阳性）。"""
        self._write("CMakeLists.txt",
                    "cmake_minimum_required(VERSION 3.12)\nproject(x CXX)\n")
        empty = self.root / "empty-bin"
        empty.mkdir()
        config = self._write("ci.toml",
            '[env]\nPATH = "{0}"\n[test]\nframework = "none"\n'.format(
                str(empty).replace("\\", "/")))
        code, _output = _run(config, ["--check-config"])
        self.assertEqual(code, 2)

    def test_relative_tool_path_is_config_error(self):
        """CI-1：``[tools]`` 相对路径在加载期报配置错误，而不是运行期 127。"""
        self._write("CMakeLists.txt",
                    "cmake_minimum_required(VERSION 3.12)\nproject(x CXX)\n")
        config = self._write("ci.toml",
            '[tools]\ncmake = "toolbin/cmake"\n'
            '[test]\nframework = "none"\n')
        code, _output = _run(config, ["--check-config"])
        self.assertEqual(code, 2)

    def test_gate_generated_file_is_cleaned_by_glob(self):
        """CI-2：门禁在 clean 之前生成的文件也要被 clean_paths glob 清理。"""
        self._write("src/CMakeLists.txt",
                    "cmake_minimum_required(VERSION 3.12)\nproject(x CXX)\n")
        artifacts = self.root / "artifacts"
        artifacts.mkdir()
        gate_tool = FakeTool(
            str(self.root), name="fake-gate",
            create_file=str(artifacts / "generated.log"),
            create_text="generated by gate\n")
        build_tool = FakeTool(str(self.root), name="fake-build")
        config = self._write("ci.toml",
            'source_dir = "src"\nclean_paths = ["artifacts/*.log"]\n'
            '[gate]\ncommands = [["{0}"]]\n'
            '[build]\nmode = "command"\ncommand = ["{1}"]\n'
            '[test]\nframework = "none"\n'.format(
                gate_tool.config_path, build_tool.config_path))
        code, output = _run(config)
        self.assertEqual(code, 0)
        self.assertFalse((artifacts / "generated.log").exists())
        self.assertIn(
            "[clean] removed {0}".format(
                os.path.join("artifacts", "generated.log")), output)

    @unittest.skipIf(os.name == "nt",
                     "平台不适用: Windows 创建符号链接需要额外权限")
    def test_clean_removes_symlinks_sharing_one_realpath(self):
        """CI-5：clean_paths 里两个指向同一目标的符号链接都要删除。"""
        self._write("src/CMakeLists.txt",
                    "cmake_minimum_required(VERSION 3.12)\nproject(x CXX)\n")
        build_dir = self.root / "build" / "ci"
        build_dir.mkdir(parents=True)
        os.symlink(str(build_dir), str(self.root / "linkA"))
        os.symlink(str(build_dir), str(self.root / "linkB"))
        build_tool = FakeTool(str(self.root), name="fake-build")
        config = self._write("ci.toml",
            'source_dir = "src"\nclean_paths = ["linkA", "linkB"]\n'
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(build_tool.config_path))
        code, output = _run(config)
        self.assertEqual(code, 0)
        self.assertFalse(os.path.lexists(str(self.root / "linkA")))
        self.assertFalse(os.path.lexists(str(self.root / "linkB")))
        # display_path 会解析符号链接，所以显示名是目标目录；关键断言是删除
        # 条目数（build 目录 + 两个链接），而不是显示文本。
        self.assertIn("[clean] removed 3 path(s)", output)


class TestRecursiveCleanGlob(unittest.TestCase):
    """clean_paths 的 ``**`` 是加载期配置错误（不静默降级成单段 glob）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, text):
        path = self.root / name
        if not path.parent.is_dir():
            os.makedirs(str(path.parent))
        path.write_text(text, encoding="utf-8")
        return path

    def _config(self):
        self._write("src/CMakeLists.txt",
                    "cmake_minimum_required(VERSION 3.12)\nproject(x CXX)\n")
        build_tool = FakeTool(str(self.root), name="fake-build")
        config = self._write(
            "ci.toml",
            'source_dir = "src"\nclean_paths = ["artifacts/**"]\n'
            '[build]\nmode = "command"\ncommand = ["{0}"]\n'
            '[test]\nframework = "none"\n'.format(build_tool.config_path))
        return config, build_tool

    def test_check_config_and_execution_both_exit_two(self):
        config, build_tool = self._config()
        for extra in (["--check-config"], None):
            if extra is None:
                code, _output = _run(config)
            else:
                code, _output = _run(config, extra)
            self.assertEqual(2, code)
        # 配置错误在产生任何副作用之前收口（不跑 build、不建日志目录）。
        self.assertFalse(os.path.exists(build_tool.calls_path))
        self.assertFalse((self.root / "ci-logs").exists())


if __name__ == "__main__":
    unittest.main()
