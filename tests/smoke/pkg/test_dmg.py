# -*- coding: utf-8 -*-
"""macOS dmg 冒烟测试：真实 hdiutil 端到端（其它平台跳过）。

R3P-1：hdiutil 会给自己追加 ``.dmg`` 后缀，临时文件名不对时 dmg 打包必然
失败，同批 tar.gz/zip 也会被连带回滚。这里用真实 hdiutil 跑完整 CLI 流程：
产物必须存在、``hdiutil verify`` 通过；同批多格式时三种产物 + SHA256SUMS
都要保留。
"""

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest

from tests.support.pkg.fs import toml_quote, write_text
from tests.support.pkg.macho import write_macho
from tests.support.pkg.platform import macos_only

from cxx_tools.pkg.cli import main


@macos_only("dmg 由 macOS 的 hdiutil 生成")
class TestDmgSmoke(unittest.TestCase):
    """真实 hdiutil 下的 dmg 产物契约。"""

    def setUp(self):
        """创建临时工程目录与 Mach-O 预编译入口。"""
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-dmg-smoke-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.binary = write_macho(os.path.join(self.tmp, "prebuilt"))

    def _write_config(self, formats):
        """写一份 no_build 预编译配置，返回路径。

        Args:
            formats (iterable[str]): 请求的包格式。

        Returns:
            str: 配置文件路径。
        """
        return write_text(
            os.path.join(self.tmp, "cxx_pkg.toml"),
            '[project]\nname= "dmgdemo"\nversion= "1.0.0"\n\n[build]\n'
            'no_build= true\nbinary= %s\n\n[package]\nformats= [%s]\n'
            'install_dir= "/opt/dmgdemo"\n'
            % (toml_quote(self.binary),
               ", ".join(toml_quote(fmt) for fmt in formats)))

    def _run(self, formats):
        """跑一次真实 CLI 打包，返回到产物目录。

        Args:
            formats (iterable[str]): 请求的包格式。

        Returns:
            str: 产物目录。
        """
        config = self._write_config(formats)
        with contextlib.redirect_stdout(io.StringIO()):
            status = main(["--config", config, "--quiet"])
        self.assertEqual(0, status)
        return os.path.join(self.tmp, "dist")

    def test_dmg_is_created_and_verifies(self):
        """dmg 正常生成，且能被 hdiutil verify 校验通过。"""
        dist = self._run(["dmg"])
        dmg = os.path.join(dist, "dmgdemo-1.0.0-x86_64.dmg")
        self.assertTrue(os.path.isfile(dmg), os.listdir(dist))
        result = subprocess.run(["hdiutil", "verify", dmg],
                                capture_output=True, text=True)
        self.assertEqual(0, result.returncode,
                         (result.stdout or "") + (result.stderr or ""))
        self.assertIn("verif", (result.stdout + result.stderr).lower())
        # 失败运行会留下 .tmp.dmg 孤儿；成功运行目录里只应有最终产物与
        # 校验和文件。
        self.assertEqual(
            sorted(["dmgdemo-1.0.0-x86_64.dmg", "SHA256SUMS"]),
            sorted(os.listdir(dist)))

    def test_dmg_batch_does_not_roll_back_other_formats(self):
        """同批 tar.gz/zip/dmg：dmg 不再失败，已成功格式不被连带回滚。"""
        dist = self._run(["tar.gz", "zip", "dmg"])
        expected = sorted([
            "SHA256SUMS",
            "dmgdemo-1.0.0-x86_64.dmg",
            "dmgdemo-1.0.0-x86_64.tar.gz",
            "dmgdemo-1.0.0-x86_64.zip",
        ])
        self.assertEqual(expected, sorted(os.listdir(dist)))
        with open(os.path.join(dist, "SHA256SUMS"),
                  encoding="utf-8") as stream:
            self.assertEqual(3, len(stream.readlines()))


if __name__ == "__main__":
    unittest.main()
