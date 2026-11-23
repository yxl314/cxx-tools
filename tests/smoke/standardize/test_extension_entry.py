# -*- coding: utf-8 -*-
"""扩展流程的入口冒烟：python -m 能走通配置、执行和退出码。"""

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


class TestExtensionEntry(unittest.TestCase):
    """standardize 扩展流程与 ci 后置 hook 的模块入口。"""

    def test_standardize_extension_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = FakeTool(tmp, name="fake-extension")
            (root / "standardize.toml").write_text(
                '[standardize]\npaths = ["."]\nformat = false\ntidy = false\n'
                'extensions = [{{ name = "project-extra", '
                'check = ["{0}", "--check"], '
                'apply = ["{0}", "--apply"] }}]\n'.format(
                    tool.config_path),
                encoding="utf-8")
            code, _stdout, stderr = run_module(
                ["cxx_tools.standardize", "--root", tmp, "--check"], root)
        self.assertEqual(code, 0, stderr)

    def test_ci_hook_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build = FakeTool(tmp, name="fake-build")
            hook = FakeTool(tmp, name="fake-hook")
            (root / "ci.toml").write_text(
                '[build]\nmode = "command"\ncommand = ["{0}"]\n'
                '[test]\nframework = "none"\n'
                '[hooks]\npost = ["{1}"]\n'.format(
                    build.config_path, hook.config_path), encoding="utf-8")
            code, _stdout, stderr = run_module(
                ["cxx_tools.ci", "-c", str(root / "ci.toml")], root)
        self.assertEqual(code, 0, stderr)


if __name__ == "__main__":
    unittest.main()
