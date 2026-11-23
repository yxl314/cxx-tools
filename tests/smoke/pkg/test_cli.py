# -*- coding: utf-8 -*-
"""CLI 冒烟测试：核心流程走通 + 退出码 + Ctrl-C 干净退出。

外部工具用假可执行文件（tests/support/fake_bin.py）编排，不依赖真实工具链。
"""

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup, subprocess_env

setup()

from tests.support.pkg.binaries import default_install_dir, write_binary
from tests.support.pkg.fake_bin import write_fake_executable
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fs import ensure_parent, toml_quote, write_text
from tests.support.pkg.platform import posix_only

from cxx_tools.pkg import __version__
from cxx_tools.pkg.cli import main

CLI = [sys.executable, "-m", "cxx_tools.pkg"]


class TestCli(unittest.TestCase):
    """命令行冒烟：帮助/版本/错误路径与一条核心打包 happy path。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-smoke-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.binary = write_binary(os.path.join(self.tmp, "prebuilt"))
        self.chain = use_fake_toolchain(self, self.tmp)

    def _write_config(self, name="smoke"):
        """写一份预编译最小配置并返回路径（install_dir 按平台取合法值）。"""
        install_dir = default_install_dir("/opt/" + name)
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        return write_text(
            os.path.join(self.tmp, "cxx_tools.pkg.toml"),
            '[project]\nname= "%s"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= "tar.gz"\n%s'
            % (name, toml_quote(self.binary), install_line))

    def test_help_exits_zero(self):
        """--help 退出 0。"""
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as context:
                main(["--help"])
        self.assertEqual(0, context.exception.code)

    def test_version_exits_zero(self):
        """--version 退出 0 并输出公开版本号。"""
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as context:
                main(["--version"])
        self.assertEqual(0, context.exception.code)
        self.assertIn(__version__, out.getvalue())

    def test_missing_config_fails_cleanly(self):
        """配置不存在返回 2，不打印 traceback。"""
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = main(["--config", os.path.join(self.tmp, "absent.toml")])
        self.assertEqual(2, status)
        self.assertNotIn("Traceback", err.getvalue())

    def test_malformed_toml_fails_cleanly(self):
        """TOML 语法错误返回 2，不打印 traceback。"""
        import contextlib
        import io
        path = write_text(os.path.join(self.tmp, "broken.toml"),
                          '[project\nname= "broken"\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = main(["--config", path])
        self.assertEqual(2, status)
        self.assertNotIn("Traceback", err.getvalue())

    def test_missing_project_name_fails_cleanly(self):
        """缺项目名返回 2，不打印 traceback。"""
        import contextlib
        import io
        path = write_text(os.path.join(self.tmp, "noname.toml"),
                          '[project]\nname= ""\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = main(["--config", path])
        self.assertEqual(2, status)
        self.assertNotIn("Traceback", err.getvalue())

    def test_core_packaging_flow_exits_zero(self):
        """核心流程：加载配置 → staging → tar.gz，退出 0。"""
        import contextlib
        import io
        path = self._write_config()
        with contextlib.redirect_stdout(io.StringIO()):
            status = main(["--config", path, "--quiet"])
        self.assertEqual(0, status)
        dist = os.path.join(self.tmp, "dist")
        self.assertTrue([name for name in os.listdir(dist)
                         if name.endswith(".tar.gz")])

    def test_default_config_name_is_read_from_cwd(self):
        """不带 --config 时读取工作目录下的 cxx_tools.pkg.toml。"""
        import contextlib
        import io
        work = os.path.join(self.tmp, "work")
        os.makedirs(work)
        install_dir = default_install_dir("/opt/default")
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        write_text(os.path.join(work, "cxx_tools.pkg.toml"),
                   '[project]\nname= "default"\n\n[build]\n'
                   'no_build= true\nbinary= %s\n\n'
                   '[package]\nformats= ["tar.gz"]\n%s'
                   % (toml_quote(self.binary), install_line))
        old_cwd = os.getcwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(work)
        with contextlib.redirect_stdout(io.StringIO()):
            status = main(["--quiet"])
        self.assertEqual(0, status)


if __name__ == "__main__":
    unittest.main()
