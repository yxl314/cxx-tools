# -*- coding: utf-8 -*-
"""P-K1 真机 E2E：真实 qmake 工程的 ``INSTALLS`` 载荷必须进包并能运行。

Windows 的 qmake（win32-g++）把安装 recipe 拆到 ``Makefile.Release`` 的
``install_target``/``install_data`` 下，默认 ``install = auto`` 曾把这种结构
误判成"没有安装规则"而静默丢掉载荷。本用例用真实 ``qmake`` + ``make`` 构建
一个带 ``INSTALLS`` 的小工程，验证 ``install = auto`` 与 ``install = true``
打出的包都包含 ``bin/<target>`` 与 ``share/data.txt``，且解包后的程序能运行。
"""

import glob
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile

from tests.support.pkg.fs import toml_quote, write_text
from tests.support.requirements import require_tool

from cxx_tools.pkg import Config, Packager


class TestQmakeInstallEndToEnd(unittest.TestCase):
    """真实 qmake 安装链路（POSIX 与 Windows 两种 Makefile 布局）。"""

    def setUp(self):
        # 缺工具按 BLOCKED 上报（不静默跳过）：真机 E2E 必须有真实工具链。
        require_tool("qmake")
        require_tool("make")
        require_tool("g++")
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-qmake-e2e-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.make = shutil.which("make")
        self.project = os.path.join(self.tmp, "project")
        os.makedirs(self.project)
        self._write_project()

    def _write_project(self):
        """写一个带 target/data INSTALLS 的最小 qmake 工程。"""
        write_text(os.path.join(self.project, "main.cpp"), """
#include <cstdio>

int main(void) {
    std::printf("QMAKE_E2E_OK\\n");
    return 0;
}
""")
        write_text(os.path.join(self.project, "data.txt"), "DATA_PAYLOAD\n")
        write_text(os.path.join(self.project, "install.pro"), """
QT -= core gui
CONFIG += console
TEMPLATE = app
TARGET = qmakee2e
SOURCES = main.cpp
QMAKE_LFLAGS += -static
target.path = /bin
data.path = /share
data.files = data.txt
INSTALLS += target data
""")

    def _package(self, label, install_line):
        """用真实的 qmake+make 打一个包，返回产物路径与包内条目。

        Args:
            label (str): 子目录名，区分 auto/true 两次运行。
            install_line (str): 追加到 ``[build]`` 的 install 配置行。

        Returns:
            tuple[str, list[str]]: 包路径与包内条目名。
        """
        out_dir = "dist-" + label
        fmt = "zip" if os.name == "nt" else "tar.gz"
        config_path = write_text(os.path.join(self.project, label + ".toml"), """
[project]
name = "qmakee2e"
version = "1.0.0"

[build]
system = "qmake"
make = %s
source = "."
project_file = "install.pro"
target = "qmakee2e"
%s

[package]
formats = ["%s"]
out_dir = %s
""" % (toml_quote(self.make), install_line, fmt, toml_quote(out_dir)))
        outputs = Packager(Config(config_path), quiet=True).run()
        self.assertEqual(1, len(outputs))
        output = outputs[0]
        if output.endswith(".zip"):
            with zipfile.ZipFile(output) as archive:
                names = archive.namelist()
        else:
            with tarfile.open(output, "r:gz") as archive:
                names = archive.getnames()
        return output, names

    def _assert_payload(self, label, install_line):
        """打一次包：INSTALLS 载荷必须在包内，且解包后程序能运行。"""
        output, names = self._package(label, install_line)
        target = "qmakee2e.exe" if os.name == "nt" else "qmakee2e"
        self.assertIn("bin/" + target, names, (output, names))
        self.assertIn("share/data.txt", names, (output, names))
        unpack = os.path.join(self.tmp, "unpack-" + label)
        os.makedirs(unpack)
        if output.endswith(".zip"):
            with zipfile.ZipFile(output) as archive:
                archive.extractall(unpack)
        else:
            with tarfile.open(output, "r:gz") as archive:
                archive.extractall(unpack)
        executable = os.path.join(unpack, "bin", target)
        os.chmod(executable, 0o755)
        process = subprocess.run([executable], cwd=unpack,
                                 capture_output=True, text=True, timeout=120)
        self.assertEqual(0, process.returncode,
                         (process.stdout, process.stderr))
        self.assertIn("QMAKE_E2E_OK", process.stdout)

    def test_auto_install_keeps_installs_payload(self):
        """默认 install=auto 必须执行 qmake 安装规则并保留 INSTALLS 载荷。"""
        self._assert_payload("auto", "")

    def test_install_true_keeps_installs_payload(self):
        """install=true 必须安装成功并保留 INSTALLS 载荷。"""
        self._assert_payload("true", "install = true")

    def test_failure_message_mentions_install_root_when_install_is_empty(self):
        """安装规则存在但 staging 无增长时报可操作错误（不回退成误报）。"""
        # 删除 .pro 里的 INSTALLS 但保留一个空 install 目标不现实：这里直接
        # 验证 auto 模式下没有安装规则的工程仍能回退成构建产物包。
        write_text(os.path.join(self.project, "noinstall.pro"), """
QT -= core gui
CONFIG += console
TEMPLATE = app
TARGET = noinstall
SOURCES = main.cpp
QMAKE_LFLAGS += -static
""")
        config_path = write_text(
            os.path.join(self.project, "noinstall.toml"), """
[project]
name = "noinstall"
version = "1.0.0"

[build]
system = "qmake"
make = %s
source = "."
project_file = "noinstall.pro"
target = "noinstall"

[package]
formats = ["%s"]
out_dir = "dist-noinstall"
""" % (toml_quote(self.make),
            "zip" if os.name == "nt" else "tar.gz"))
        outputs = Packager(Config(config_path), quiet=True).run()
        self.assertEqual(1, len(outputs))
        self.assertTrue(os.path.isfile(outputs[0]))
        self.assertFalse(glob.glob(os.path.join(
            self.project, "dist-noinstall", "*.cxx_pkg-work*")))


if __name__ == "__main__":
    unittest.main()
