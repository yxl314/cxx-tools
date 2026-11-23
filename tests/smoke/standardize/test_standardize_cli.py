# -*- coding: utf-8 -*-
"""standardize 命令行入口冒烟测试（clang-format 用假工具）。"""

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.ci.fakes import FakeTool
from tests.support.ci.module_runner import run_module


def _run(args, cwd):
    """运行 standardize 模块入口。

    Args:
        args (list[str]): 模块参数。
        cwd (str | Path): 工作目录。

    Returns:
        tuple[int, str, str]: 退出码与输出。
    """
    return run_module(["cxx_tools.standardize"] + list(args), cwd)


class TestStandardizeCli(unittest.TestCase):
    """``python -m cxx_tools.standardize`` 的核心流程可走通。"""

    def test_help_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, stdout, _stderr = _run(["--help"], tmp)
        self.assertEqual(code, 0)
        self.assertIn("clang-format/clang-tidy", stdout)

    def test_version_exits_zero(self):
        from cxx_tools.standardize import cli
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as raised:
                cli.main(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("cxx-standardize", out.getvalue())

    def test_apply_argument_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _stdout, _stderr = _run(["--keep-stage"], tmp)
            self.assertEqual(code, 2)
            code, _stdout, _stderr = _run(["--apply", "--diff", "x.diff"], tmp)
            self.assertEqual(code, 2)

    def test_minimal_project_check_reports_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                encoding="utf-8")
            (root / ".clang-tidy").write_text("Checks: '-*'\n",
                                              encoding="utf-8")
            (root / "main.cpp").write_text("int main(){return 0;}\n",
                                           encoding="utf-8")
            formatter = FakeTool.clang_format(
                tmp, replace=[["int main(){", "int main() {"]])
            (root / "standardize.toml").write_text(
                '[standardize]\npaths = ["main.cpp"]\ntidy = false\n'
                'format = true\nclang_format = "{0}"\n'.format(
                    formatter.config_path), encoding="utf-8")
            code, _stdout, stderr = _run(["--root", tmp, "--check"], root)
        self.assertEqual(code, 1, stderr)


if __name__ == "__main__":
    unittest.main()
