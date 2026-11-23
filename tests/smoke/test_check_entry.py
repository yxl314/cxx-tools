# -*- coding: utf-8 -*-
"""仓库根 ``check.py`` 门禁入口的冒烟测试。

以子进程运行 check.py，验证分派与退出码合并；被检查工程使用
tests/support 的假构建工具，不依赖真实 cmake/make。
"""

import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

import check as check_entry

setup()

from tests.support.ci.fakes import FakeTool

CHECK = Path(PROJECT_ROOT) / "check.py"


def _decode(data):
    return (data or b"").decode("utf-8", "replace")


def _run(args, cwd):
    process = subprocess.Popen(
        [sys.executable, str(CHECK)] + args, cwd=str(cwd),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stdout, stderr = process.communicate(timeout=60)
    return (process.returncode, _decode(stdout), _decode(stderr))


def _write_ci_config(root, command):
    lines = [
        "[build]",
        'mode = "command"',
        'command = ["{0}"]'.format(command),
        "",
        "[test]",
        'framework = "none"',
        "",
    ]
    path = os.path.join(root, "ci.toml")
    with open(path, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines))
    return path


class TestCheckEntry(unittest.TestCase):
    """check.py 的参数、分派与退出码合并。"""

    def test_help_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, stdout, _stderr = _run(["--help"], tmp)
        self.assertEqual(code, 0)
        self.assertIn("Run ci pipeline and standardize check", stdout)

    def test_unknown_stage_is_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _stdout, stderr = _run(["bogus"], tmp)
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", stderr)

    def test_missing_cxx_tools_is_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _stdout, stderr = _run(
                ["ci", "--root", tmp,
                 "--cxx-tools", os.path.join(tmp, "nope")], tmp)
        self.assertEqual(code, 2)
        self.assertIn("cannot find cxx_tools", stderr)

    def test_root_must_be_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _stdout, stderr = _run(
                ["ci", "--root", os.path.join(tmp, "missing")], tmp)
        self.assertEqual(code, 2)
        self.assertIn("root is not a directory", stderr)

    def test_ci_stage_runs_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(tmp, name="fake-build",
                            create_file=os.path.join(tmp, "built.txt"))
            _write_ci_config(tmp, tool.config_path)
            code, _stdout, stderr = _run(
                ["ci", "--root", tmp, "--cxx-tools", PROJECT_ROOT,
                 "--jobs", "2"], tmp)
            self.assertEqual(code, 0, stderr)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "built.txt")))

    def test_failed_stage_returns_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(tmp, name="fake-fail", exit_code=1)
            _write_ci_config(tmp, tool.config_path)
            code, _stdout, _stderr = _run(
                ["ci", "--root", tmp, "--cxx-tools", PROJECT_ROOT], tmp)
        self.assertEqual(code, 1)

    def test_config_error_dominates(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(tmp, name="fake-fail", exit_code=1)
            _write_ci_config(tmp, tool.config_path)
            code, _stdout, _stderr = _run(
                ["all", "--root", tmp, "--cxx-tools", PROJECT_ROOT], tmp)
        self.assertEqual(code, 2)

    def test_jobs_zero_passes_cpu_count_to_stage_environment(self):
        expected = os.cpu_count() or 4
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(tmp, name="fake-build", env_name="JOBS")
            _write_ci_config(tmp, tool.config_path)
            code, _stdout, stderr = _run(
                ["ci", "--root", tmp, "--cxx-tools", PROJECT_ROOT,
                 "--jobs", "0"], tmp)
            env_file = Path(tool.calls_path + ".env")
            self.assertTrue(env_file.is_file())
            self.assertIn("JOBS={0}".format(expected),
                          env_file.read_text(encoding="utf-8"))
        self.assertEqual(code, 0, stderr)

    @unittest.skipIf(os.name == "nt",
                     "只有 POSIX 的信号退出码才会得到负 returncode")
    def test_stage_killed_by_signal_is_interrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                code = check_entry.run_stage(
                    "ci",
                    [sys.executable, "-c",
                     "import os, signal; "
                     "os.kill(os.getpid(), signal.SIGTERM)"], tmp)
        self.assertEqual(code, check_entry.EXIT_INTERRUPTED)

    def test_stage_commands_passes_configs_and_extra_args(self):
        commands = dict(check_entry.stage_commands(
            "all", "/cxx/ci", "/proj", 2,
            ci_config="/proj/tools/ci.toml",
            style_config="/proj/tools/standardize.toml",
            extra_args=["--jobs", "8"]))
        ci = commands["ci"]
        style = commands["style"]
        self.assertEqual(ci[ci.index("--config") + 1], "/proj/tools/ci.toml")
        self.assertEqual(style[style.index("--config") + 1],
                         "/proj/tools/standardize.toml")
        self.assertEqual(ci[-2:], ["--jobs", "8"])
        self.assertEqual(style[-2:], ["--jobs", "8"])

    def test_split_passthrough_keeps_args_after_double_dash(self):
        self.assertEqual(
            check_entry._split_passthrough(
                ["style", "--root", "x", "--", "--jobs", "8"]),
            (["style", "--root", "x"], ["--jobs", "8"]))
        self.assertEqual(check_entry._split_passthrough(["ci"]),
                         (["ci"], []))

    def test_missing_ci_config_is_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _stdout, stderr = _run(
                ["ci", "--root", tmp, "--cxx-tools", PROJECT_ROOT,
                 "--ci-config", "tools/missing.toml"], tmp)
        self.assertEqual(code, 2)
        self.assertIn("--ci-config not found", stderr)

    def test_ci_config_is_passed_to_cxx_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(tmp, name="fake-build",
                            create_file=os.path.join(tmp, "built.txt"))
            tools_dir = os.path.join(tmp, "tools")
            os.makedirs(tools_dir)
            ci_config = os.path.join(tools_dir, "ci.toml")
            with open(ci_config, "w", encoding="utf-8") as stream:
                stream.write(
                    '[build]\nmode = "command"\ncommand = ["{0}"]\n\n'
                    '[test]\nframework = "none"\n'.format(
                        tool.config_path))
            code, _stdout, stderr = _run(
                ["ci", "--root", tmp, "--cxx-tools", PROJECT_ROOT,
                 "--ci-config", "tools/ci.toml"], tmp)
            self.assertEqual(code, 0, stderr)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "built.txt")))

    def test_style_config_and_passthrough_args_reach_standardize(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                encoding="utf-8")
            (root / "main.cpp").write_text("int main(){return 0;}\n",
                                           encoding="utf-8")
            formatter = FakeTool(tmp, name="clang-format", read_stdin=True,
                                 echo_stdin=True)
            tools_dir = root / "tools"
            tools_dir.mkdir()
            (tools_dir / "standardize.toml").write_text(
                '[standardize]\npaths = ["main.cpp"]\ntidy = false\n'
                'format = true\ndiff = "tools.diff"\n'
                'clang_format = "{0}"\n'.format(
                    formatter.config_path), encoding="utf-8")
            code, _stdout, stderr = _run(
                ["style", "--root", tmp, "--cxx-tools", PROJECT_ROOT,
                 "--style-config", "tools/standardize.toml",
                 "--", "--diff", "passthrough.diff"], tmp)
            self.assertEqual(code, 0, stderr)
            # 配置被传入：--diff 透传参数覆盖了配置文件里的 tools.diff。
            self.assertTrue((root / "passthrough.diff").is_file())
            self.assertFalse((root / "standardize.diff").is_file())

    def test_style_config_alone_is_used_without_passthrough(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                encoding="utf-8")
            (root / "main.cpp").write_text("int main(){return 0;}\n",
                                           encoding="utf-8")
            formatter = FakeTool(tmp, name="clang-format", read_stdin=True,
                                 echo_stdin=True)
            tools_dir = root / "tools"
            tools_dir.mkdir()
            (tools_dir / "standardize.toml").write_text(
                '[standardize]\npaths = ["main.cpp"]\ntidy = false\n'
                'format = true\ndiff = "tools.diff"\n'
                'clang_format = "{0}"\n'.format(
                    formatter.config_path), encoding="utf-8")
            code, _stdout, stderr = _run(
                ["style", "--root", tmp, "--cxx-tools", PROJECT_ROOT,
                 "--style-config", "tools/standardize.toml"], tmp)
            self.assertEqual(code, 0, stderr)
            self.assertTrue((root / "tools.diff").is_file())

    def test_finds_cxx_tools_from_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = FakeTool(tmp, name="fake-build",
                            create_file=os.path.join(tmp, "built.txt"))
            _write_ci_config(tmp, tool.config_path)
            environment = dict(os.environ)
            environment["CXX_TOOLS_HOME"] = PROJECT_ROOT
            process = subprocess.Popen(
                [sys.executable, str(CHECK), "ci", "--root", tmp],
                cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=environment)
            _stdout, stderr = process.communicate(timeout=60)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "built.txt")))
        self.assertEqual(process.returncode, 0, _decode(stderr))


if __name__ == "__main__":
    unittest.main()
