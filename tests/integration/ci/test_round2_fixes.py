# -*- coding: utf-8 -*-
"""第二轮 ci 修复（CI2-1..CI2-7）的端到端回归测试。

覆盖从真实配置加载到流水线执行的完整链路；外部工具仍用 ``sys.executable``
与平台自带脚本，不依赖 qmake/cmake（示例工程的真实构建由修复报告里的双平台
exe 矩阵覆盖）：

- CI2-2：从项目根之外启动时，gate 的相对脚本按项目根解析后仍可执行；
- CI2-3：gate 脚本参数里的 cmd 元字符（``|``/``&``/括号）不被二次解释；
- CI2-5：``output.dir`` 位于构建目录内时，clean 保留 gate 日志；
- CI2-6：custom argv 指向构建产物时，干净树 ``--check-config`` 不报错且能跑通。
"""

from pathlib import Path
import contextlib
import io as io_module
import os
import sys
import tempfile
import unittest


from cxx_tools.ci.cli import main


def _run(config, extra=None, cwd=None):
    """在进程内跑一次流水线，返回 (退出码, stdout)；cwd 在执行期间切换。"""
    out = io_module.StringIO()
    argv = ["-c", str(config)]
    if extra:
        argv.extend(extra)
    previous = os.getcwd()
    if cwd is not None:
        os.chdir(str(cwd))
    try:
        with contextlib.redirect_stdout(out):
            code = main(argv)
    finally:
        os.chdir(previous)
    return code, out.getvalue()


def _python_path():
    """返回适合写进 TOML basic string 的 Python 解释器路径。"""
    return sys.executable.replace("\\", "/")


def _write_script(path, content):
    """写平台脚本：Windows 写 .bat，POSIX 写带执行位的 .sh。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path.write_text(content.replace("\n", "\r\n"), encoding="utf-8",
                        newline="")
    else:
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)
    return path


class _PipelineTestCase(unittest.TestCase):
    """临时项目根与常用配置写入。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class TestRelativeScriptsAndBatchArguments(_PipelineTestCase):
    """CI2-2/CI2-3：相对脚本路径与批处理参数。"""

    def _gate_script(self):
        """生成记录参数的 gate 脚本，以及一个什么都不做的 hook 脚本。"""
        hook_name = "hook.bat" if os.name == "nt" else "hook.sh"
        hook = self.root / "scripts" / hook_name
        if os.name == "nt":
            _write_script(hook, "@echo off\r\nexit /b 0\r\n")
            name = "gate.bat"
            _write_script(
                self.root / "scripts" / name,
                "@echo off\r\n"
                "> gate-args.txt echo GATE1=[%1] GATE2=[%2]\r\n"
                "exit /b 0\r\n")
        else:
            _write_script(hook, "#!/bin/sh\nexit 0\n")
            name = "gate.sh"
            _write_script(
                self.root / "scripts" / name,
                "#!/bin/sh\n"
                "printf 'GATE1=[%s] GATE2=[%s]\\n' \"$1\" \"$2\" "
                "> gate-args.txt\n")
        return name, hook_name

    def _config(self, name, hook_name):
        return self._write("ci.toml", "\n".join([
            'name = "relative-scripts"',
            'build_dir = "build/ci"',
            "",
            "[build]",
            'mode = "command"',
            'command = ["{0}", "-c", "pass"]'.format(_python_path()),
            "",
            "[gate]",
            'commands = [["scripts/{0}", "a|b&c(d)", "x y"]]'.format(name),
            "",
            "[hooks]",
            'post = ["scripts/{0}"]'.format(hook_name),
            "",
        ]))

    def test_gate_runs_from_outside_project_root_with_relative_script(self):
        name, hook_name = self._gate_script()
        config = self._config(name, hook_name)
        base = Path(tempfile.mkdtemp(prefix="ci-base-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(str(base),
                                                           ignore_errors=True))
        code, output = _run(config, cwd=base)
        self.assertEqual(0, code, output)
        self.assertIn("hook:post  ok", output)

    def test_batch_metacharacter_arguments_are_not_reinterpreted(self):
        name, hook_name = self._gate_script()
        config = self._config(name, hook_name)
        code, output = _run(config)
        self.assertEqual(0, code, output)
        args_file = self.root / "gate-args.txt"
        self.assertTrue(args_file.is_file(), output)
        content = args_file.read_text(encoding="utf-8")
        self.assertIn("a|b&c(d)", content)
        self.assertIn("x y", content)


class TestCleanKeepsNestedLogDir(_PipelineTestCase):
    """CI2-5：output.dir 位于 build_dir 内时 gate 日志不被 clean 删除。"""

    def test_gate_log_survives_clean(self):
        config = self._write("ci.toml", "\n".join([
            'name = "output-in-build"',
            'build_dir = "build/ci"',
            "",
            "[output]",
            'dir = "build/ci/logs"',
            "",
            "[build]",
            'mode = "command"',
            'command = ["{0}", "-c", "pass"]'.format(_python_path()),
            "",
            "[gate]",
            'commands = [["{0}", "-c", "pass"]]'.format(_python_path()),
            "",
        ]))
        code, output = _run(config)
        self.assertEqual(0, code, output)
        logs = self.root / "build" / "ci" / "logs"
        self.assertTrue((logs / "gate" / "gate-01.log").is_file(), output)
        self.assertTrue((logs / "build.log").is_file(), output)
        self.assertIn("kept log dir", output)


class TestCustomArgvBuildArtifact(_PipelineTestCase):
    """CI2-6：custom argv 指向构建产物。"""

    def test_clean_tree_check_config_and_pipeline_pass(self):
        # 构建产物是一个能直接执行的程序：复制当前解释器并按平台补 .exe，
        # 执行时追加 -c pass 立即成功退出（文件内容在 Windows 上必须是真实
        # 可执行体，空文件会被 CreateProcess 拒绝）。
        #
        # Windows 上不能只复制 python.exe：它依赖解释器目录里的 python3xx.dll/
        # vcruntime（应用目录、System32、PATH 依次查找）。非交互环境（例如
        # git-bash 里用绝对路径启动解释器）PATH 通常不含解释器目录，复制件会
        # 以 STATUS_DLL_NOT_FOUND (0xC0000135) 失败；把 DLL 一并复制到产物旁边
        # 让本用例与宿主 PATH 无关。
        self._write("make_artifact.py", "\n".join([
            "import glob",
            "import os",
            "import shutil",
            "import sys",
            "os.makedirs('build/ci', exist_ok=True)",
            "name = 'artifact' + ('.exe' if os.name == 'nt' else '')",
            "path = os.path.join('build/ci', name)",
            "shutil.copy2(sys.executable, path)",
            "if os.name == 'nt':",
            "    interpreter = os.path.dirname(sys.executable)",
            "    for dll in glob.glob(os.path.join(interpreter, '*.dll')):",
            "        if os.path.isfile(dll):",
            "            shutil.copy2(dll, 'build/ci')",
            "os.chmod(path, 0o755)",
            "",
        ]))
        config = self._write("ci.toml", "\n".join([
            'name = "custom-argv-artifact"',
            'build_dir = "build/ci"',
            "",
            "[build]",
            'mode = "command"',
            'command = ["{0}", "make_artifact.py"]'.format(_python_path()),
            "",
            "[test]",
            'framework = "custom"',
            'commands = [["build/ci/artifact", "-c", "pass"]]',
            "",
        ]))
        check_code, check_output = _run(config, ["--check-config"])
        self.assertEqual(0, check_code, check_output)
        code, output = _run(config)
        self.assertEqual(0, code, output)
        self.assertIn("test       ok", output)


if __name__ == "__main__":
    unittest.main()
