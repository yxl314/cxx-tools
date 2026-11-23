# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.cli`` 的单元测试：命令行入口的退出码与输出契约。"""

import contextlib
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock


from tests.support.pkg.binaries import default_install_dir, write_binary
from tests.support.pkg.pe import write_pe
from tests.support.pkg.fake_command import use_fake_toolchain
from tests.support.pkg.fs import toml_quote, write_text

from cxx_tools.pkg import __version__, cli
from cxx_tools.common import host
from tests.support.pkg.platform import posix_only
from cxx_tools.pkg.cli import main
from cxx_tools.common.log import set_quiet


class TestCli(unittest.TestCase):
    """main() 的退出码、模式互斥与新增选项（--jobs/--keep-work）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-cli-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        set_quiet(False)
        self.addCleanup(set_quiet, False)
        self.binary = write_binary(os.path.join(self.tmp, "prebuilt-app"))
        self.chain = use_fake_toolchain(self, self.tmp)
        install_dir = default_install_dir()
        install_line = ('install_dir= %s\n' % toml_quote(install_dir)
                        if install_dir else "")
        self.config = write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "demo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            "%s" % (toml_quote(self.binary), install_line))

    def _main(self, argv):
        """运行 main() 并捕获 stdout/stderr，返回 (status, out, err)。"""
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main(argv)
        return status, out.getvalue(), err.getvalue()

    def test_help_exits_zero(self):
        """--help 以状态 0 退出。"""
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as context:
                main(["--help"])
        self.assertEqual(0, context.exception.code)

    def test_help_documents_list_builds_staging(self):
        """--list 的 help 明确说明会执行构建与依赖部署，避免误以为只读。"""
        help_text = " ".join(cli._build_parser().format_help().split())
        self.assertIn("--list", help_text)
        self.assertIn("build staging", help_text)
        self.assertIn("print the manifest", help_text)

    def test_version_prints_public_version(self):
        """--version 输出公开版本号并以 0 退出。"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as context:
                main(["--version"])
        self.assertEqual(0, context.exception.code)
        self.assertIn(__version__, out.getvalue())

    def test_missing_config_returns_two(self):
        """配置不存在是配置错误（退出码 2）。"""
        status, _out, _err = self._main(
            ["--config", os.path.join(self.tmp, "absent.toml")])
        self.assertEqual(2, status)

    def test_check_config_returns_zero_without_dist(self):
        """--check-config 通过返回 0，且不创建 dist。"""
        status, _out, _err = self._main(
            ["--config", self.config, "--check-config"])
        self.assertEqual(0, status)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_check_config_unknown_key_returns_two(self):
        """--check-config 严格模式把未知键当配置错误。"""
        path = write_text(
            os.path.join(self.tmp, "bad.toml"),
            '[project]\nname= "demo"\n\n[build]\ntargt= "typo"\n')
        status, _out, err = self._main(["--config", path, "--check-config"])
        self.assertEqual(2, status)
        self.assertNotEqual("", err)

    def test_invalid_common_config_returns_two_with_prefix(self):
        """同目录公共配置非法时按配置错误退出 2，错误带工具前缀。"""
        write_text(os.path.join(self.tmp, "cxx_tools.toml"),
                   'unknown_key = 1\n')
        status, _out, err = self._main(
            ["--config", self.config, "--check-config"])
        self.assertEqual(2, status)
        self.assertIn("[cxx-pkg] ERROR:", err)
        self.assertIn("unknown_key", err)

    def test_dry_run_returns_zero_without_dist(self):
        """--dry-run 打印计划后返回 0，不创建 dist。"""
        status, out, _err = self._main(
            ["--config", self.config, "--dry-run"])
        self.assertEqual(0, status)
        self.assertNotEqual("", out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist")))

    def test_list_returns_zero_without_package(self):
        """--list 只打印 manifest 后返回 0。"""
        status, out, _err = self._main(["--config", self.config, "--list"])
        self.assertEqual(0, status)
        self.assertNotEqual("", out)
        dist = os.path.join(self.tmp, "dist")
        names = sorted(os.listdir(dist)) if os.path.isdir(dist) else []
        self.assertFalse([name for name in names
                          if name.endswith((".tar.gz", ".zip"))])

    def test_run_returns_zero_and_creates_package(self):
        """默认 run 返回 0 并生成包文件。"""
        status, _out, _err = self._main(
            ["--config", self.config, "--no-build", "--quiet"])
        self.assertEqual(0, status)
        dist = os.path.join(self.tmp, "dist")
        self.assertTrue([name for name in os.listdir(dist)
                         if name.endswith(".tar.gz")])

    def test_quiet_flag_suppresses_normal_output(self):
        """--quiet 抑制普通输出（只保留警告/错误）。"""
        status, out, _err = self._main(
            ["--config", self.config, "--no-build", "--quiet"])
        self.assertEqual(0, status)
        self.assertEqual("", out)

    def test_log_file_captures_output(self):
        """--log-file 写入完整输出（结果不只留在终端）。"""
        log = os.path.join(self.tmp, "logs", "pkg.log")
        status, _out, _err = self._main(
            ["--config", self.config, "--check-config", "--log-file", log,
             "--quiet"])
        self.assertEqual(0, status)
        self.assertTrue(os.path.isfile(log))
        with open(log, "r", encoding="utf-8") as stream:
            self.assertNotEqual("", stream.read())

    def test_invalid_log_file_path_returns_two(self):
        """--log-file 路径错误按路径错误返回 2。"""
        blocker = write_text(os.path.join(self.tmp, "blocked"),
                             "not a directory\n")
        status, _out, _err = self._main(
            ["--config", self.config, "--log-file",
             os.path.join(blocker, "pkg.log")])
        self.assertEqual(2, status)

    def test_jobs_negative_value_exits_two(self):
        """--jobs < 0 是用法错误（argparse 退出码 2）。"""
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as context:
                main(["--config", self.config, "--check-config", "--jobs", "-1"])
        self.assertEqual(2, context.exception.code)

    def test_jobs_zero_uses_default(self):
        """--jobs 0 使用默认并行度，不报用法错误。"""
        status, _out, _err = self._main(
            ["--config", self.config, "--check-config", "--jobs", "0"])
        self.assertEqual(0, status)

    def test_jobs_valid_value_passes(self):
        """--jobs 合法值被接受，预检通过。"""
        status, _out, _err = self._main(
            ["--config", self.config, "--check-config", "--jobs", "2"])
        self.assertEqual(0, status)

    def test_keep_work_flag_leaves_work_dir(self):
        """--keep-work 成功后保留工作目录供检查。"""
        status, _out, _err = self._main(
            ["--config", self.config, "--no-build", "--quiet", "--keep-work"])
        self.assertEqual(0, status)
        dist = os.path.join(self.tmp, "dist")
        self.assertTrue(any(os.path.isdir(os.path.join(dist, name))
                            for name in os.listdir(dist)))

    @posix_only("GLIBC 超限是 POSIX 失败路径")
    def test_pack_error_returns_one(self):
        """打包执行失败（GLIBC 超限）按运行期失败返回 1。"""
        self.chain.runner.version_info_output = "Name: GLIBC_2.34\n"
        path = write_text(
            os.path.join(self.tmp, "glibc.toml"),
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            'install_dir= "/opt/demo"\nmax_glibc= "2.28"\n'
            % toml_quote(self.binary))
        status, _out, _err = self._main(["--config", path, "--quiet"])
        self.assertEqual(1, status)

    def test_pack_error_on_windows_missing_dll_returns_one(self):
        """Windows 上 PE 依赖缺失按运行期失败返回 1。"""
        if not host.is_windows():
            self.skipTest("平台不适用: 仅 Windows 的 PE 依赖闭包失败路径")
        broken = write_pe(os.path.join(self.tmp, "broken.exe"),
                          ["libmissing.dll"])
        path = write_text(
            os.path.join(self.tmp, "broken.toml"),
            '[project]\nname= "demo"\n\n[build]\nno_build= true\n'
            'binary= %s\n\n[package]\nformats= ["tar.gz"]\n'
            'install_dir= ""\n' % toml_quote(broken))
        status, _out, _err = self._main(["--config", path, "--quiet"])
        self.assertEqual(1, status)

    def test_interrupt_returns_130_without_traceback(self):
        """Ctrl-C 走干净收尾：退出码 130，只输出 interrupted。"""
        with mock.patch("cxx_tools.pkg.cli.Packager",
                        side_effect=KeyboardInterrupt):
            status, out, _err = self._main(["-c", self.config])
        self.assertEqual(130, status)
        self.assertIn("interrupted", out)

    def test_unexpected_os_error_returns_one(self):
        """输出流等边界 OSError 收敛为退出码 1，不打印 traceback。"""
        with mock.patch("cxx_tools.pkg.cli.Packager",
                        side_effect=OSError("stream closed")):
            status, _out, err = self._main(["-c", self.config])
        self.assertEqual(1, status)
        self.assertIn("stream closed", err)


if __name__ == "__main__":
    unittest.main()
