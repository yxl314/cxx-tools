# -*- coding: utf-8 -*-
"""P-K2 真机 E2E：静态 PIE 程序打包后必须仍可运行。

``gcc -static-pie`` 产物带 ``PT_DYNAMIC``（自重定位用）但没有 ``PT_INTERP``；
旧实现会把它当动态可执行文件执行 ``patchelf --set-rpath``，打包 exit 0 但
解包后的产物运行段错误（rc 139）。本用例真实编译 static-pie、真实打包、
解包后运行，并断言产物字节未被改写。
"""

import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest

from tests.support.pkg.fs import write_text
from tests.support.pkg.platform import linux_only
from tests.support.requirements import require_tool

from cxx_tools.pkg import Config, Packager


def _sha256(path):
    """返回文件 SHA256。"""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        digest.update(stream.read())
    return digest.hexdigest()


@linux_only("静态 PIE 与 patchelf 是 Linux/ELF 工具链语义")
class TestStaticPieEndToEnd(unittest.TestCase):
    """真实 gcc static-pie → 打包 → 解包 → 运行。"""

    def setUp(self):
        require_tool("gcc")
        # patchelf 必须真实存在：缺 patchelf 时旧实现也会跳过改写，无法
        # 暴露本缺陷。
        require_tool("patchelf")
        require_tool("readelf")
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-static-pie-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.source = os.path.join(self.tmp, "main.c")
        write_text(self.source, "int main(void) { return 0; }\n")
        self.binary = os.path.join(self.tmp, "sp")
        process = subprocess.run(
            ["gcc", "-static-pie", "-o", self.binary, self.source],
            capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise AssertionError(
                "BLOCKED: gcc -static-pie unsupported: %s"
                % (process.stdout + process.stderr))

    def _package(self):
        """打包 static-pie 可执行文件并返回 tar.gz 路径。"""
        config_path = write_text(os.path.join(self.tmp, "cxx_pkg.toml"), """
[project]
name = "statspie"
version = "1.0.0"

[build]
no_build = true
binary = "sp"
target = "sp"

[package]
formats = ["tar.gz"]
""")
        outputs = Packager(Config(config_path), quiet=True).run()
        self.assertEqual(1, len(outputs))
        return outputs[0]

    def test_static_pie_package_runs_and_binary_is_unchanged(self):
        """静态 PIE 产物不被 patchelf 改写，解包后运行返回 0。"""
        before_digest = _sha256(self.binary)
        before_size = os.path.getsize(self.binary)
        output = self._package()
        unpack = os.path.join(self.tmp, "unpack")
        os.makedirs(unpack)
        with tarfile.open(output, "r:gz") as archive:
            archive.extractall(unpack)
        executable = os.path.join(unpack, "opt", "statspie", "sp")
        self.assertTrue(os.path.isfile(executable), executable)
        # patchelf 一旦改写，文件大小和字节都会变（实测 862264 → 893553）。
        self.assertEqual(before_size, os.path.getsize(executable))
        self.assertEqual(before_digest, _sha256(executable))
        process = subprocess.run([executable], capture_output=True,
                                 text=True, timeout=120)
        self.assertEqual(0, process.returncode,
                         (process.stdout, process.stderr))


if __name__ == "__main__":
    unittest.main()
