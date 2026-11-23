# -*- coding: utf-8 -*-
"""Windows 真机集成测试：真实构建、PE 导入闭包与自包含 zip。

只在 Windows 宿主运行：POSIX 上由 ``tests/unit/test_windows.py`` 用构造的 PE
fixture 模拟 Windows 逻辑，真机才能验证 MSYS2/MinGW 产物、``windeployqt``
与 Windows 加载器的实际行为。缺少工具链时跳过并说明原因（不记为通过）。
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
import zipfile

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup, subprocess_env

setup()

from tests.support.pkg.fs import toml_quote, write_text
from tests.support.pkg.pe import write_pe
from tests.support.pkg.platform import windows_only
from tests.support.requirements import require_tool

from cxx_tools.pkg import Config, Packager
from cxx_tools.common import host
from cxx_tools.pkg.errors import PackError
from cxx_tools.pkg.deps.pe import (import_basename, is_pe, is_system_dll,
                              read_imports)

CLI = [sys.executable, "-m", "cxx_tools.pkg"]


def _compiler_directory():
    """返回提供 C++ 编译器的目录（同时是 MinGW 运行时 DLL 所在目录）。

    Returns:
        str: 编译器所在目录；找不到时返回空字符串。
    """
    for name in ("g++.exe", "g++", "clang++.exe", "clang++"):
        found = shutil.which(name)
        if found:
            return os.path.dirname(found)
    return ""


def _cmake_args():
    """返回适合本机的 CMake 生成器参数。

    Returns:
        str: 需要传给 ``-G`` 时返回 ``-G Ninja``，否则返回空字符串。
    """
    if shutil.which("ninja"):
        return "-G Ninja"
    return ""


def _clean_path():
    """返回去掉 MSYS2/MinGW 目录的 PATH。

    打包产物必须自包含：如果 exe 还依赖构建机 ``ucrt64\\bin`` 里的 DLL，
    去掉 PATH 后运行就会失败。

    Returns:
        str: 干净的 PATH。
    """
    entries = []
    for item in os.environ.get("PATH", "").split(os.pathsep):
        lowered = item.lower().replace("/", "\\")
        if any(token in lowered for token in ("msys", "mingw", "ucrt64")):
            continue
        entries.append(item)
    return os.pathsep.join(entries)


def _run_executable(executable, env_extra=None):
    """在干净 PATH 下运行可执行文件。

    Args:
        executable (str): 可执行文件路径。
        env_extra (dict): 额外覆盖的环境变量。

    Returns:
        tuple[int, str]: 退出码与合并输出。
    """
    env = dict(os.environ)
    env["PATH"] = _clean_path()
    if env_extra:
        env.update(env_extra)
    process = subprocess.Popen([executable], env=env,
                               stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT)
    output, _ = process.communicate(timeout=300)
    return process.returncode, output.decode("utf-8", "replace")


def _extract(zip_path):
    """把 zip 解压到临时目录。

    Args:
        zip_path (str): zip 路径。

    Returns:
        str: 解压目录。
    """
    root = tempfile.mkdtemp(prefix="cxx-pkg-native-run-")
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(root)
    return root


def _missing_imports(root, executable):
    """按 Windows 加载器规则检查包内非系统导入是否齐全。

    主程序（及其目录里的 Qt DLL、插件）从主程序所在目录解析依赖；包内其它
    目录里的独立工具 exe 从它自己所在目录解析。

    Args:
        root (str): 解压出来的包根目录。
        executable (str): 主程序路径。

    Returns:
        list[str]: 缺失依赖说明（空列表表示自包含）。
    """
    app_dir = os.path.dirname(executable)
    missing = []
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(base, name)
            if not is_pe(path):
                continue
            directory = os.path.dirname(path)
            normalized = os.path.normcase(directory)
            app_normalized = os.path.normcase(app_dir)
            if (normalized == app_normalized or
                    normalized.startswith(app_normalized + os.sep)):
                base_dir = app_dir
            else:
                base_dir = directory
            for imported in read_imports(path):
                dll = import_basename(imported)
                if not dll or is_system_dll(dll):
                    continue
                entries = [entry.lower() for entry in os.listdir(base_dir)]
                if dll.lower() in entries:
                    continue
                missing.append("%s (needed by %s)" % (dll, name))
    return missing


def _write_cmake_project(root, name, install_rules="", marker=None):
    """写一个最小 CMake + C++ 工程。

    Args:
        root (str): 工程父目录。
        name (str): 工程/目标名。
        install_rules (str): 追加到 CMakeLists.txt 的 install() 规则。
        marker (str): 程序运行输出的标记文本；默认使用目标名。

    Returns:
        str: 工程源码目录。
    """
    source = os.path.join(root, "project")
    os.makedirs(source)
    marker = marker or (name + "-ok")
    write_text(os.path.join(source, "CMakeLists.txt"), """
cmake_minimum_required(VERSION 3.16)
project(%(name)s LANGUAGES CXX)

add_executable(%(name)s main.cpp)
%(install)s
""" % {"name": name, "install": install_rules})
    # 用 iostream/string 而不是 printf：这样一定导入 MSYS2/MinGW 的
    # libstdc++/libgcc 运行时 DLL，PE 导入闭包才有东西可验证。
    write_text(os.path.join(source, "main.cpp"), """
#include <iostream>
#include <string>

int main() {
    std::string text = "%(marker)s";
    std::cout << text << std::endl;
    return 0;
}
""" % {"marker": marker})
    return source


def _write_config(root, name, source="project", cmake_args="", lib_dirs="",
                  formats="zip", install_dir="", extra=""):
    """写 cxx_tools.pkg.toml 并返回路径。

    Args:
        root (str): 工程根目录（配置文件所在目录）。
        name (str): 项目名。
        source (str): ``[build] source``。
        cmake_args (str): ``[build] cmake_args``。
        lib_dirs (str): ``[build] lib_dirs``；空值表示不写。
        formats (str): ``[package] formats``。
        install_dir (str): ``[package] install_dir``；空值表示不写。
        extra (str): 追加到文件末尾的 TOML 片段。

    Returns:
        str: 配置文件路径。
    """
    lines = [
        "[project]",
        'name= "%s"\n' % name,
        'version= "0.1.0"\n',
        "",
        "[build]",
        'system= "cmake"\n',
        'source= %s\n' % toml_quote(source),
        'build_dir= "build"\n',
        'target= "%s"\n' % name,
        'cmake_args= %s\n' % toml_quote(cmake_args),
    ]
    if lib_dirs:
        lines.append('lib_dirs= %s\n' % toml_quote(lib_dirs))
    lines.extend(["", "[package]", 'formats= "%s"\n' % formats])
    if install_dir:
        lines.append('install_dir= %s\n' % toml_quote(install_dir))
    lines.append('out_dir= "dist"\n')
    text = "\n".join(lines) + "\n" + extra
    return write_text(os.path.join(root, "cxx_tools.pkg.toml"), text)


def _write_qt_cmake_project(root, name, widgets, marker=None):
    """写一个最小 Qt CMake 工程。

    Args:
        root (str): 工程父目录。
        name (str): 目标名。
        widgets (bool): True 用 Qt Widgets（GUI），False 只用 QtCore。
        marker (str): 程序运行输出的标记文本。

    Returns:
        str: 工程源码目录。
    """
    source = os.path.join(root, "project")
    os.makedirs(source)
    marker = marker or (name + "-ok")
    components = "Widgets" if widgets else "Core"
    write_text(os.path.join(source, "CMakeLists.txt"), """
cmake_minimum_required(VERSION 3.16)
project(%(name)s LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_AUTOMOC ON)
find_package(QT NAMES Qt6 Qt5 REQUIRED COMPONENTS %(components)s)
find_package(Qt${QT_VERSION_MAJOR} REQUIRED COMPONENTS %(components)s)

add_executable(%(name)s main.cpp)
target_link_libraries(%(name)s PRIVATE
                      Qt${QT_VERSION_MAJOR}::%(components)s)
""" % {"name": name, "components": components})
    if widgets:
        code = """
#include <QApplication>
#include <QTimer>
#include <QWidget>
#include <cstdio>

int main(int argc, char** argv) {
    QApplication application(argc, argv);
    QWidget window;
    window.resize(160, 120);
    std::printf("%(marker)s platform=%%s\\n",
                application.platformName().toUtf8().constData());
    window.show();
    QTimer::singleShot(0, &application, &QApplication::quit);
    return application.exec();
}
""" % {"marker": marker}
    else:
        code = """
#include <QCoreApplication>
#include <cstdio>

int main(int argc, char** argv) {
    QCoreApplication application(argc, argv);
    std::printf("%(marker)s qt=%%s\\n", qVersion());
    return 0;
}
""" % {"marker": marker}
    write_text(os.path.join(source, "main.cpp"), code)
    return source


def _qt_prefix():
    """从 PATH 里的 windeployqt 推导 Qt 安装前缀。

    Returns:
        str: Qt 前缀目录；找不到时返回空字符串。
    """
    for name in ("windeployqt.exe", "windeployqt6.exe", "windeployqt"):
        found = shutil.which(name)
        if found:
            return os.path.dirname(os.path.dirname(found))
    return ""


@windows_only("Windows 真机工具链（PE/windeployqt）")
class WindowsNativeBuildTests(unittest.TestCase):
    """真实 CMake + MinGW 构建 → PE 闭包 → zip → 干净 PATH 运行。"""

    def setUp(self):
        require_tool("cmake")
        if not _compiler_directory():
            raise AssertionError(
                "BLOCKED: no C++ compiler (g++/clang++) found in PATH"
                "（该环境无法验证此用例，不记为通过）")
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-native-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _lib_dirs(self):
        return _compiler_directory().replace("\\", "/")

    def test_cmake_project_zip_is_self_contained(self):
        name = "nativezip"
        marker = "windows-native-zip-ok"
        _write_cmake_project(self.tmp, name, marker=marker)
        config = Config(_write_config(
            self.tmp, name, cmake_args=_cmake_args(),
            lib_dirs=self._lib_dirs()))
        outputs = Packager(config, formats=["zip"], quiet=True).run()
        self.assertEqual(1, len(outputs), outputs)
        self.assertTrue(os.path.isfile(outputs[0]))
        with zipfile.ZipFile(outputs[0]) as archive:
            names = archive.namelist()
        self.assertIn(name + ".exe", names)
        root = _extract(outputs[0])
        executable = os.path.join(root, name + ".exe")
        self.assertEqual([], _missing_imports(root, executable))
        code, output = _run_executable(executable)
        self.assertEqual(0, code, output)
        self.assertIn(marker, output)

    def test_cmake_install_rules_land_inside_staging(self):
        """install() 规则装进 staging，而不是默认的 Program Files 目录树。"""
        name = "nativeinstall"
        marker = "windows-native-install-ok"
        rules = ("install(TARGETS %s RUNTIME DESTINATION bin)\n"
                 "install(FILES data.txt DESTINATION share/%s)" % (name, name))
        source = _write_cmake_project(self.tmp, name, install_rules=rules,
                                      marker=marker)
        write_text(os.path.join(source, "data.txt"), "payload\n")
        config = Config(_write_config(
            self.tmp, name, cmake_args=_cmake_args(),
            lib_dirs=self._lib_dirs()))
        outputs = Packager(config, formats=["zip"], quiet=True).run()
        with zipfile.ZipFile(outputs[0]) as archive:
            names = sorted(archive.namelist())
        self.assertIn("bin/" + name + ".exe", names)
        self.assertIn("share/%s/data.txt" % name, names)
        self.assertFalse([item for item in names if "Program Files" in item],
                         names)
        root = _extract(outputs[0])
        executable = os.path.join(root, "bin", name + ".exe")
        self.assertEqual([], _missing_imports(root, executable))
        code, output = _run_executable(executable)
        self.assertEqual(0, code, output)
        self.assertIn(marker, output)

    def test_non_ascii_workdir_builds_and_packages(self):
        """UTF-8 中文工程路径：构建、PE 解析与 zip 写入都不能出问题。"""
        name = "nativenonascii"
        marker = "windows-native-nonascii-ok"
        work = os.path.join(self.tmp, "桌面-中文-工程")
        os.makedirs(work)
        _write_cmake_project(work, name, marker=marker)
        config = Config(_write_config(
            work, name, cmake_args=_cmake_args(),
            lib_dirs=self._lib_dirs()))
        outputs = Packager(config, formats=["zip"], quiet=True).run()
        self.assertEqual(1, len(outputs), outputs)
        self.assertTrue(outputs[0].endswith("-win64.zip"), outputs[0])
        self.assertTrue(os.path.isfile(
            os.path.join(work, "dist", "SHA256SUMS")))
        root = _extract(outputs[0])
        executable = os.path.join(root, name + ".exe")
        code, output = _run_executable(executable)
        self.assertEqual(0, code, output)
        self.assertIn(marker, output)

    def test_cli_rejects_posix_formats_and_install_dir(self):
        """Windows 上 deb/run/rpm 与 Linux install_dir 必须干净退出 2。"""
        binary = write_pe(os.path.join(self.tmp, "prebuilt.exe"), [])
        formats_config = _write_config(
            self.tmp, "nativeprebuilt", formats="deb")
        process = subprocess.Popen(
            CLI + ["-c", formats_config], env=subprocess_env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output, _ = process.communicate(timeout=300)
        text = output.decode("utf-8", "replace")
        self.assertEqual(2, process.returncode, text)
        self.assertIn("not supported on Windows", text)
        self.assertNotIn("Traceback", text)

        install_config = write_text(
            os.path.join(self.tmp, "install.toml"), """
[project]
name = "nativeprebuilt"
version = "0.1.0"

[build]
no_build = true
binary = %s

[package]
formats = "zip"
install_dir = "/opt/nativeprebuilt"
""" % toml_quote(binary))
        process = subprocess.Popen(
            CLI + ["-c", install_config], env=subprocess_env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output, _ = process.communicate(timeout=300)
        text = output.decode("utf-8", "replace")
        self.assertEqual(2, process.returncode, text)
        self.assertIn("install_dir must be empty", text)
        self.assertNotIn("Traceback", text)

    def test_unresolved_dll_dependency_is_actionable(self):
        """非系统 DLL 缺失时报出 DLL + 引用者，并提示配置 lib_dirs。"""
        name = "nativedep"
        _write_cmake_project(self.tmp, name)
        # 先按正常配置打包，确认编译器确实动态链接了运行时 DLL；静态链接
        # 的工具链没有可解析的第三方依赖，本用例不适用（跳过而非失败）。
        probe_config = Config(_write_config(
            self.tmp, name, cmake_args=_cmake_args(),
            lib_dirs=self._lib_dirs()))
        probe_output = Packager(probe_config, formats=["zip"],
                                quiet=True).run()
        probe_root = _extract(probe_output[0])
        executable = [entry for entry in os.listdir(probe_root)
                      if entry.lower().endswith(".exe")][0]
        imported = read_imports(os.path.join(probe_root, executable))
        dynamic = [item for item in imported
                   if not is_system_dll(import_basename(item))]
        if not dynamic:
            self.skipTest("compiler links its runtime statically; "
                          "there is no third-party DLL to resolve")
        # 故意不配 lib_dirs：MinGW 的 libstdc++/libgcc 无法解析。
        config = Config(_write_config(self.tmp, name,
                                      cmake_args=_cmake_args()))
        with self.assertRaises(PackError) as context:
            Packager(config, formats=["zip"], quiet=True).run()
        message = str(context.exception)
        self.assertIn("unresolved Windows DLL dependencies", message)
        self.assertIn(name + ".exe", message)
        self.assertIn("lib_dirs", message)

    def test_cross_section_is_ignored_on_windows(self):
        """Windows 上 [cross] 被忽略：预检通过，构建命令里没有 toolchain。"""
        name = "nativecross"
        marker = "windows-native-cross-ok"
        _write_cmake_project(self.tmp, name, marker=marker)
        config = Config(_write_config(
            self.tmp, name, cmake_args=_cmake_args(),
            lib_dirs=self._lib_dirs(),
            extra='\n[cross]\nenabled= true\n'
                  'toolchain= "C:/definitely/missing/toolchain.cmake"\n'))
        Packager(config, formats=["zip"]).check_config()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            outputs = Packager(config, formats=["zip"]).run()
        text = output.getvalue()
        self.assertNotIn("-DCMAKE_TOOLCHAIN_FILE", text)
        self.assertTrue(os.path.isfile(outputs[0]))
        root = _extract(outputs[0])
        code, run_output = _run_executable(
            os.path.join(root, name + ".exe"))
        self.assertEqual(0, code, run_output)
        self.assertIn(marker, run_output)


@windows_only("Windows 真机工具链（PE/windeployqt）")
class WindowsNativeQtTests(unittest.TestCase):
    """真实 Qt6/Qt5 部署：windeployqt、插件校验与 headless 运行。"""

    def setUp(self):
        require_tool("cmake")
        self.tmp = tempfile.mkdtemp(prefix="cxx-pkg-native-qt-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.prefix = _qt_prefix()
        if not self.prefix:
            raise AssertionError(
                "BLOCKED: windeployqt not found"
                "（该环境无法验证此用例，不记为通过）")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _config(self, name):
        return Config(_write_config(
            self.tmp, name, cmake_args=_cmake_args(),
            lib_dirs=_compiler_directory().replace("\\", "/"),
            extra='\n[qt]\nenabled= "auto"\nprefix= %s\n'
                  % toml_quote(self.prefix)))

    def test_qt_console_package_has_no_platform_plugins(self):
        """只链接 QtCore 的控制台程序：没有 platforms/，但能独立运行。"""
        name = "nativeqtconsole"
        marker = "windows-native-qt-console-ok"
        _write_qt_cmake_project(self.tmp, name, widgets=False, marker=marker)
        outputs = Packager(self._config(name), formats=["zip"],
                           quiet=True).run()
        with zipfile.ZipFile(outputs[0]) as archive:
            names = sorted(archive.namelist())
        self.assertFalse([item for item in names
                          if item.startswith("platforms/")], names)
        root = _extract(outputs[0])
        executable = os.path.join(root, name + ".exe")
        self.assertEqual([], _missing_imports(root, executable))
        code, output = _run_executable(executable)
        self.assertEqual(0, code, output)
        self.assertIn(marker, output)

    def test_qt_gui_package_runs_headless(self):
        """GUI 程序：平台插件齐全，用 offscreen 平台在干净 PATH 下能跑。"""
        name = "nativeqtgui"
        marker = "windows-native-qt-gui-ok"
        _write_qt_cmake_project(self.tmp, name, widgets=True, marker=marker)
        outputs = Packager(self._config(name), formats=["zip"],
                           quiet=True).run()
        with zipfile.ZipFile(outputs[0]) as archive:
            names = sorted(archive.namelist())
        self.assertIn("platforms/qwindows.dll", names)
        self.assertIn("platforms/qoffscreen.dll", names)
        root = _extract(outputs[0])
        executable = os.path.join(root, name + ".exe")
        self.assertEqual([], _missing_imports(root, executable))
        code, output = _run_executable(
            executable, {"QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(0, code, output)
        # Windows 控制台把 C++ 的 \n 转成 \r\n；按行尾归一化后比较，
        # 避免断言依赖平台换行符，也不依赖 "=" 后是否有空格。
        normalized = output.replace("\r\n", "\n").strip()
        self.assertIn(marker, normalized)
        self.assertIn("platform=offscreen", normalized)


if __name__ == "__main__":
    unittest.main()
