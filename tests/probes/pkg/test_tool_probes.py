# -*- coding: utf-8 -*-
"""pkg 模块的外部工具最小探针（表驱动，一行一个用例）。"""

import os
from pathlib import Path
import sys

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.probe_factory import register


def _qmake_prefix_is_dir(result):
    """qmake 报告的 Qt 安装前缀必须是已存在目录。"""
    return result.returncode == 0 and os.path.isdir(result.output.strip())


def _windeployqt_help_runs(result):
    """windeployqt --help 只要进程能启动即可（帮助文本可能写 stderr）。"""
    return isinstance(result.returncode, int) and result.output is not None


SPECS = [
    {"name": "CmakeProbe", "test": "test_cmake_version_runs",
     "needs": "cmake", "argv": lambda: ["cmake", "--version"],
     "doc": "cmake 能启动并返回版本。"},
    {"name": "QmakeVersionProbe", "test": "test_qmake_query_version_runs",
     "needs": "qmake", "argv": lambda: ["qmake", "-query", "QT_VERSION"],
     "doc": "qmake -query QT_VERSION 能返回版本。"},
    {"name": "QtPrefixProbe", "test": "test_qmake_reports_existing_prefix",
     "needs": "qmake",
     "argv": lambda: ["qmake", "-query", "QT_INSTALL_PREFIX"],
     "check": _qmake_prefix_is_dir,
     "doc": "qmake 报告的 Qt 安装前缀存在。"},
    {"name": "ReadelfProbe", "test": "test_readelf_version_runs",
     "needs": "readelf", "platform": "posix",
     "reason": "平台不适用: readelf 用于 POSIX ELF 依赖收集，Windows 走 PE 解析",
     "argv": lambda: ["readelf", "--version"],
     "doc": "readelf 能启动。"},
    {"name": "LddProbe", "test": "test_ldd_version_runs", "needs": "ldd",
     "platform": "posix",
     "reason": "平台不适用: ldd 用于 POSIX ELF 依赖收集，Windows 走 PE 解析",
     "argv": lambda: ["ldd", "--version"], "doc": "ldd 能启动。"},
    {"name": "PatchelfProbe", "test": "test_patchelf_version_runs",
     "needs": "patchelf", "platform": "posix",
     "reason": "平台不适用: patchelf 是 POSIX 打包工具",
     "argv": lambda: ["patchelf", "--version"], "doc": "patchelf 能启动。"},
    {"name": "RpmbuildProbe", "test": "test_rpmbuild_version_runs",
     "needs": "rpmbuild", "platform": "posix",
     "reason": "平台不适用: rpmbuild 是 POSIX 打包工具",
     "argv": lambda: ["rpmbuild", "--version"], "doc": "rpmbuild 能启动。"},
    {"name": "DpkgDebProbe", "test": "test_dpkg_deb_version_runs",
     "needs": "dpkg-deb", "platform": "posix",
     "reason": "平台不适用: dpkg-deb 是 POSIX 打包工具",
     "argv": lambda: ["dpkg-deb", "--version"], "doc": "dpkg-deb 能启动。"},
    {"name": "FakerootProbe", "test": "test_fakeroot_version_runs",
     "needs": "fakeroot", "platform": "posix",
     "reason": "平台不适用: fakeroot 是 POSIX 打包工具",
     "argv": lambda: ["fakeroot", "--version"], "doc": "fakeroot 能启动。"},
    {"name": "WindeployqtProbe", "test": "test_windeployqt_help_runs",
     "needs": "windeployqt", "platform": "windows",
     "reason": "平台不适用: windeployqt 只在 Windows 宿主可用",
     "argv": lambda: ["windeployqt", "--help"], "check": _windeployqt_help_runs,
     "doc": "windeployqt 能启动。"},
]

register(globals(), SPECS)
