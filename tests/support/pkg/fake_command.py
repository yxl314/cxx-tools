# -*- coding: utf-8 -*-
"""假的外部命令端口：替身产品模块里的 ``run``，记录调用并返回受控结果。

产品代码用 ``from ..support.command import run`` 取到模块级名字，因此测试按
模块替换 ``run`` 属性即可把外部边界换成替身（不启动任何真实外部工具）。
副作用（写安装产物、构建产物、包文件、Qt 插件）由本模块提供的 effect 编排；
unit / integration 测试统一通过 :class:`FakeToolchain` 注入，并在清理阶段恢复。
"""

import importlib
import os

from cxx_tools.common import host
from cxx_tools.pkg.errors import PackError
from tests.support.pkg.binaries import executable_name, write_binary
from tests.support.pkg.elf import write_elf
from tests.support.pkg.fake_bin import FakeBin
from tests.support.pkg.fs import write_text

DEFAULT_TOOLS = ("cmake", "make", "readelf", "ldd", "patchelf", "dpkg-deb",
                 "rpmbuild")

DEFAULT_MACHINE = "Advanced Micro Devices X86-64"

PRODUCT_RUN_MODULES = (
    "cxx_tools.pkg.deps.elf",
    "cxx_tools.pkg.build.builder",
    "cxx_tools.pkg.stage.stager",
    "cxx_tools.pkg.qt.deployer",
    "cxx_tools.pkg.layout",
    "cxx_tools.pkg.report",
    "cxx_tools.pkg.formats.deb",
    "cxx_tools.pkg.formats.rpm",
)

PRODUCT_WARN_MODULES = (
    "cxx_tools.pkg.deps.pe",
    "cxx_tools.pkg.build.builder",
    "cxx_tools.pkg.qt.deployer",
    "cxx_tools.pkg.stage.stager",
    "cxx_tools.pkg.config.reader",
    "cxx_tools.pkg.preflight",
    "cxx_tools.pkg.report",
)


class FakeCall(object):
    """一次被记录的外部命令调用。

    Args:
        command (list[str]): 命令与参数。
        cwd (str): 工作目录。
        env (dict): 环境变量覆盖。
    """

    def __init__(self, command, cwd=None, env=None):
        """保存调用信息。"""
        self.command = [str(item) for item in command]
        self.cwd = cwd
        self.env = dict(env or {})

    def __repr__(self):
        """返回便于断言的表示。"""
        return "FakeCall(%r)" % (self.command,)


def contains(token):
    """返回"命令参数包含 token"的匹配器。"""
    return lambda call: token in call.command


def executable(name):
    """返回"命令的 basename 等于 name"的匹配器。"""
    return lambda call: os.path.basename(call.command[0]) == name


def executable_contains(name, token):
    """返回"命令属于 name 且参数含 token"的匹配器。"""
    return lambda call: (os.path.basename(call.command[0]) == name and
                         token in call.command)


def tool(name):
    """返回"命令本身是工具 name"的匹配器（兼容 Windows 的 .EXE）。"""
    wanted = name.lower()

    def matcher(call):
        base = os.path.basename(call.command[0]).lower()
        return base == wanted or base.startswith(wanted + ".")

    return matcher


def any_tool(name):
    """返回"任一参数是工具 name"的匹配器（兼容 fakeroot 前缀包装）。"""
    wanted = name.lower()

    def matcher(call):
        for item in call.command:
            base = os.path.basename(item).lower()
            if base == wanted or base.startswith(wanted + "."):
                return True
        return False

    return matcher


class FakeCommandRunner(object):
    """``run(command, cwd, env, check)`` 的替身。

    默认按工具语义返回受控输出：readelf -h 返回架构、readelf -d 返回 NEEDED、
    readelf --version-info 返回 GLIBC、ldd 返回不可执行、cmake --version 返回
    版本号；其余命令返回 0 与空输出。可用 :meth:`expect` 覆盖单条命令。
    """

    def __init__(self):
        """初始化替身。"""
        self.calls = []
        self.handlers = []
        self.cmake_version = "3.20.0"
        self.machine = DEFAULT_MACHINE
        self.needed_output = ""
        self.version_info_output = ""
        self.ldd_output = "not a dynamic executable\n"

    def expect(self, matcher, output="", returncode=0, effect=None):
        """登记一条命令期望。

        Args:
            matcher (callable): ``FakeCall -> bool``。
            output (str): 返回的输出文本。
            returncode (int): 返回码。
            effect (callable): ``FakeCall -> None`` 的副作用。

        Returns:
            FakeCommandRunner: self，便于链式登记。
        """
        self.handlers.append((matcher, returncode, output, effect))
        return self

    def __call__(self, command, cwd=None, env=None, check=True):
        """记录调用并返回受控结果（签名同产品 ``run``）。

        Args:
            command (list[str]): 命令与参数。
            cwd (str): 工作目录。
            env (dict): 环境变量覆盖。
            check (bool): 非零返回码是否抛 PackError。

        Returns:
            tuple[int, str]: 返回码与输出。

        Raises:
            PackError: check=True 且返回码非零。
        """
        call = FakeCall(command, cwd, env)
        self.calls.append(call)
        returncode, output, effect = self._respond(call)
        if effect is not None:
            effect(call)
        if check and returncode != 0:
            raise PackError("command failed (%s): %s" % (
                returncode, " ".join(call.command)))
        return returncode, output

    def _respond(self, call):
        """按登记顺序匹配期望，未命中时使用默认语义。"""
        for matcher, returncode, output, effect in self.handlers:
            if matcher(call):
                return returncode, output, effect
        return self._default(call)

    def _default(self, call):
        """按工具名返回默认的受控输出。"""
        name = os.path.basename(call.command[0])
        if "cmake" in name and "--version" in call.command:
            return 0, "cmake version %s\n" % self.cmake_version, None
        if "readelf" in name:
            if "-h" in call.command:
                return 0, "  Machine: %s\n" % self.machine, None
            if "-d" in call.command:
                return 0, self.needed_output, None
            if "--version-info" in call.command:
                return 0, self.version_info_output, None
        if name == "ldd":
            return 0, self.ldd_output, None
        return 0, "", None

    def commands(self):
        """返回已记录的全部命令（list[list[str]]）。"""
        return [call.command for call in self.calls]

    def command_with(self, token):
        """返回第一条包含 token 的命令；没有时返回空列表。"""
        for call in self.calls:
            if token in call.command:
                return call.command
        return []


def write_install_effect(install_dir, target, dynamic=True, imports=()):
    """返回"install 命令把 ELF 装进 staging"的副作用。

    兼容 CMake 的 ``DESTDIR`` 与 qmake 的 ``INSTALL_ROOT``：安装根是二者的值，
    其下再拼安装目录与可执行文件名。

    Args:
        install_dir (str): 目标机安装目录（如 ``/opt/app``）；空表示根。
        target (str): 可执行文件名。
        dynamic (bool): 写出的 ELF 是否带动态段。

    Returns:
        callable: ``FakeCall -> None``。
    """
    def effect(call):
        root = call.env.get("DESTDIR") or call.env.get("INSTALL_ROOT")
        if not root:
            raise AssertionError("install command has no DESTDIR/INSTALL_ROOT")
        if host.is_windows():
            path = os.path.join(root, executable_name(target))
        else:
            relative = install_dir.lstrip("/")
            path = (os.path.join(root, relative, target) if relative
                    else os.path.join(root, target))
        write_binary(path, dynamic=dynamic, imports=imports)
    return effect


def write_build_effect(build_dir, target, dynamic=True, imports=()):
    """返回"构建命令在构建目录产出可执行文件"的副作用。

    Args:
        build_dir (str): 构建目录。
        target (str): 可执行文件名。
        dynamic (bool): 写出的 ELF 是否带动态段。

    Returns:
        callable: ``FakeCall -> None``。
    """
    def effect(_call):
        write_binary(os.path.join(build_dir, executable_name(target)),
                     dynamic=dynamic, imports=imports)
    return effect


def write_deb_effect():
    """返回"dpkg-deb 产出 deb 文件"的副作用。"""
    def effect(call):
        write_text(call.command[-1], "!<arch>\nfake-deb\n")
    return effect


def write_rpm_effect(arch="x86_64", filename="fake-1.0.0-1.%s.rpm"):
    """返回"rpmbuild 在 _topdir/RPMS/<arch> 下产出 rpm"的副作用。

    Args:
        arch (str): rpm 架构名（与 ctx.arch[2] 一致）。
        filename (str): 产出文件名模板（含一个 %s）。

    Returns:
        callable: ``FakeCall -> None``。
    """
    def effect(call):
        top = ""
        for index, item in enumerate(call.command):
            if item == "--define" and index + 1 < len(call.command):
                value = call.command[index + 1]
                if value.startswith("_topdir "):
                    top = value.split(" ", 1)[1]
        if not top:
            raise AssertionError("rpmbuild call has no _topdir define")
        directory = os.path.join(top, "RPMS", arch)
        if not os.path.isdir(directory):
            os.makedirs(directory)
        write_text(os.path.join(directory, filename % arch), "fake-rpm")
    return effect


def write_windeployqt_effect(create_plugin=True, gui=True, major=6):
    """返回"windeployqt 部署 Qt 运行时"的副作用。

    Args:
        create_plugin (bool): 是否部署 platforms/qwindows.dll。
        gui (bool): 被测程序是否链接 Qt GUI。
        major (int): Qt 主版本，决定 DLL 名前缀。

    Returns:
        callable: ``FakeCall -> None``。
    """
    def effect(call):
        staging = call.command[call.command.index("--dir") + 1]
        write_text(os.path.join(staging, "Qt%dCore.dll" % major), "dll")
        if gui:
            write_text(os.path.join(staging, "Qt%dGui.dll" % major), "dll")
            if create_plugin:
                platforms = os.path.join(staging, "platforms")
                if not os.path.isdir(platforms):
                    os.makedirs(platforms)
                write_text(os.path.join(platforms, "qwindows.dll"), "dll")
    return effect


class FakeToolchain(object):
    """一次测试用的假工具链：假 PATH + 各产品模块的 run/warn 替换。

    Args:
        root (str): 临时根目录。
        tools (iterable[str]): 需要让 ``shutil.which`` 找到的工具名。
        runner (FakeCommandRunner): 可选的自定义命令替身。
    """

    def __init__(self, root, tools=DEFAULT_TOOLS, runner=None):
        """创建假工具链（此时还不修改全局状态）。"""
        self.bin = FakeBin(root, tools)
        self.runner = runner or FakeCommandRunner()
        self.warnings = []
        self._patched = []
        self._old_path = None

    def __enter__(self):
        """安装 PATH 与模块级替身。"""
        self._old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = self.bin.path_env()
        for name in PRODUCT_RUN_MODULES:
            module = importlib.import_module(name)
            self._patched.append((module, "run", module.run))
            module.run = self.runner
        for name in PRODUCT_WARN_MODULES:
            module = importlib.import_module(name)
            original = getattr(module, "warn", None)
            if original is not None:
                self._patched.append((module, "warn", original))
                module.warn = self.warnings.append
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        """恢复 PATH 与模块级替身。"""
        for module, attribute, original in reversed(self._patched):
            setattr(module, attribute, original)
        self._patched = []
        if self._old_path is not None:
            os.environ["PATH"] = self._old_path
        return False

    def install(self, case):
        """安装到用例并在清理阶段恢复。

        Args:
            case (unittest.TestCase): 用例对象。

        Returns:
            FakeToolchain: self。
        """
        case.addCleanup(self.__exit__, None, None, None)
        return self.__enter__()

    def calls(self):
        """返回已记录的命令调用列表。"""
        return self.runner.calls


def use_fake_toolchain(case, root, tools=DEFAULT_TOOLS, runner=None):
    """为用例安装假工具链的便捷入口。

    Args:
        case (unittest.TestCase): 用例对象。
        root (str): 临时根目录。
        tools (iterable[str]): 需要存在的工具名。
        runner (FakeCommandRunner): 可选的命令替身。

    Returns:
        FakeToolchain: 已安装的假工具链。
    """
    chain = FakeToolchain(root, tools=tools, runner=runner)
    return chain.install(case)
