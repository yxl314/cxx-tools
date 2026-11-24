# -*- coding: utf-8 -*-
"""CMake/qmake 构建流程的内部实现，不属于公开 API。"""

import os
import re

import shutil

from ...common import host
from ...common.buildtools import jobs_args
from ...common.log import log, warn
from ...common.process import split_args
from ..support.run import run
from ...common.fs import copy_file, find_executables
from ...common.paths import ensure_dir
from ...common.errors import ConfigError
from ..errors import PackError
from ..layout import (detect_system, find_cmake,
                      find_make, find_qmake, install_mode, qmake_project_file,
                      resolve_install_prefix)

# CMake 从 3.13 起才支持 -S/-B；低于它只能用
# "在构建目录里指向源码目录"的老写法。
CMAKE_S_B_VERSION = (3, 13)

# CMake 从 3.12 起支持 --parallel：Makefile/Ninja 生成器转成 -jN，MSBuild
# 转成 /m:N，对所有生成器通用。更老的 CMake 没有该参数；此时不再替原生
# 生成器猜 -j，避免把 -j 透传给 MSBuild/NMake 导致构建失败。
CMAKE_PARALLEL_VERSION = (3, 12)

# CMake 从 3.15 起支持 `cmake --install <dir> --prefix <p>`：安装前缀在安装
# 阶段才覆盖，不进入 configure 阶段的包配置生成，因此不会触发
# configure_package_config_file 对根前缀 "/" 的拒绝。
CMAKE_INSTALL_PREFIX_VERSION = (3, 15)

# 多配置生成器（Visual Studio、Ninja Multi-Config 等）不看 CMAKE_BUILD_TYPE，
# 必须在构建和安装时显式 --config，否则默认构建并安装 Debug。
CMAKE_BUILD_CONFIG = "Release"


def _has_cmake_define(arguments, name):
    """判断 argv 中是否已有 ``-D<name>=...`` 或 ``-D <name>=...``。"""
    prefix = "-D" + name + "="
    for index, item in enumerate(arguments):
        if item.startswith(prefix):
            return True
        if (item == "-D" and index + 1 < len(arguments)
                and arguments[index + 1].startswith(name + "=")):
            return True
    return False


def _file_has_prefix_line(path, prefix):
    """返回文件是否含以 ``prefix`` 开头的行。

    逐行读取，避免把生成的构建文件整个读进内存；读不出来时按"没有"处理，
    由调用方保守回退。

    Args:
        path (str): 文件路径。
        prefix (str): 行首前缀。

    Returns:
        bool: 存在匹配行时返回 True。
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if line.startswith(prefix):
                    return True
    except OSError:
        return False
    return False


class Builder(object):
    """把一个 C++ 项目构建到安装暂存目录中。

    Args:
        config (Config): 项目配置对象。
        stager (Stager): 负责暂存目录的对象。
        work_dir (str): 本次打包的工作目录。
        name (str): 项目名称。
        no_build (bool): 是否跳过构建并使用预编译二进制。
    """

    def __init__(self, config, stager, work_dir, name, no_build, jobs):
        """初始化构建器。

        Args:
            config (Config): 项目配置对象。
            stager (Stager): 负责暂存目录的对象。
            work_dir (str): 本次打包的工作目录。
            name (str): 项目名称。
            no_build (bool): 是否跳过构建并使用预编译二进制。
            jobs (int): 构建并行度。
        """
        self.config = config
        self.stager = stager
        self.work_dir = work_dir
        self.name = name
        self.no_build = no_build
        self.jobs = max(1, int(jobs))

    def build(self):
        """执行配置指定的构建流程。

        Returns:
            str: 已安装到暂存目录的可执行文件路径。

        Raises:
            ConfigError: 构建系统、外部工具或入口文件不满足。
            PackError: 构建系统不支持，或构建/安装结果缺失。
        """
        if self.no_build or self.config.get_bool("build", "no_build"):
            return self._use_prebuilt()
        system = detect_system(self.config)
        log("build system: %s" % system)
        if system == "cmake":
            self._build_cmake()
        elif system == "qmake":
            self._build_qmake()
        else:
            raise PackError("unsupported build system: %s" % system)
        names = [self._target_name(), self.name]
        try:
            return self.stager.locate_app(names)
        except PackError:
            # install 规则可能只来自 add_subdirectory() 里的第三方子工程：
            # 安装"成功"、staging 里也有文件，但主程序不在其中。
            build_dir = self.config.path_value(
                "build", "build_dir", "build")
            if not os.path.isdir(build_dir):
                raise
            if install_mode(self.config) == "true":
                raise PackError(
                    "install = true 要求安装结果包含主程序，但 staging 中没有"
                    " %s（%d 个文件；顶层：%s）。请修复安装规则，或改用 "
                    "install = auto/false 从构建产物打包"
                    % (self._target_name(), self._staging_file_count(),
                       ", ".join(self._staging_top_level()) or "empty"))
            warn("no installed executable named %s found in staging "
                 "(%d file(s); top level: %s); install rules did not install "
                 "the application, using build output under %s (subproject "
                 "install() rules may leak into the package; set "
                 "[build] install = false for a self-contained app)"
                 % (self._target_name(), self._staging_file_count(),
                    ", ".join(self._staging_top_level()) or "empty",
                    build_dir))
            self._fallback_binary(build_dir)
            return self.stager.locate_app(names)

    def _staging_top_level(self, limit=8):
        """返回 staging 根目录的条目名，供回退告警说明"装进来了什么"。

        Args:
            limit (int): 最多列出的条目数，超出时追加省略号。

        Returns:
            list[str]: 排序后的条目名；目录不存在时返回空列表。
        """
        try:
            names = sorted(os.listdir(self.stager.root))
        except OSError:
            return []
        if len(names) > limit:
            names = names[:limit] + ["..."]
        return names

    def _target_name(self):
        """返回目标可执行文件名。

        Returns:
            str: 配置中的 target；未配置时使用项目名。
        """
        return self.config.get("build", "target") or self.name

    def _require_tool(self, name, label):
        """要求外部工具可用。

        Args:
            name (str): 命令名或绝对路径。
            label (str): 错误信息里的用途说明。

        Returns:
            str: 可用的命令。

        Raises:
            ConfigError: 工具不存在或不可执行。
        """
        if not shutil.which(name):
            raise ConfigError("%s not found: %s" % (label, name))
        return name

    def _use_prebuilt(self):
        """把配置指定的预编译二进制复制到暂存目录。

        Returns:
            str: 暂存目录中的可执行文件路径。

        Raises:
            ConfigError: 未配置 ``build.binary``，或文件不存在。
        """
        value = self.config.path_value("build", "binary", "")
        if not value:
            raise ConfigError("build.no_build=true requires [build] binary")
        target = self._target_name()
        if host.is_windows() and not target.lower().endswith(".exe"):
            target += ".exe"
        destination = os.path.join(self.stager.app_dir, target)
        if not os.path.isfile(value):
            # copy_file 会抛 FileNotFoundError——那是实现细节，调用方只认
            # 公开异常。这里提前判一次，报出的是"你配的 binary 不存在"。
            raise ConfigError("build.binary does not exist: %s" % value)
        copy_file(value, destination)
        self.stager.app_path = destination
        log("prebuilt app: %s" % destination)
        return destination

    def _cmake_version(self, cmake):
        """读取 cmake 的主/次版本号。

        Args:
            cmake (str): cmake 命令路径。

        Returns:
            tuple[int, int] or None: 主/次版本；输出无法解析时返回 None。
        """
        _, output = run([cmake, "--version"], check=False)
        match = re.search(r"cmake version (\d+)\.(\d+)", output)
        if not match:
            return None
        return (int(match.group(1)), int(match.group(2)))

    def _make_args(self, make):
        """按本次 jobs 覆盖配置中的 -jN，保留其他 make 参数。

        只用于 qmake 的 make 调用；CMake 构建的并行度由 --parallel 负责。
        nmake/MSBuild 不接受 ``-jN``，因此由 ``jobs_args`` 按工具白名单决定
        是否追加。

        Args:
            make (str): 实际使用的 make 命令或路径。

        Returns:
            list[str]: 传给 make 的参数列表，``-jN`` 已替换为本次 jobs。
        """
        args = split_args(self.config.get("build", "make_args"))
        args = [item for item in args
                if not (item.startswith("-j") and item[2:].isdigit())]
        return jobs_args(args, self.jobs, make)

    def _cmake_make_args(self):
        """返回需要透传给 CMake 原生构建工具的额外参数。

        ``--parallel`` 已经负责并行度，因此从用户配置的 make 参数里去掉
        make 风格的 ``-jN``，其余参数（例如 ``VERBOSE=1``）原样透传。

        Returns:
            list[str]: 透传参数列表（可能为空）。
        """
        args = split_args(self.config.get("build", "make_args"))
        return [item for item in args
                if not (item.startswith("-j") and item[2:].isdigit())]

    def _multi_config(self, build_dir):
        """判断本次生成器是否多配置（VS/Ninja Multi-Config 等）。

        以配置后的 ``CMakeCache.txt`` 里的 ``CMAKE_CONFIGURATION_TYPES`` 为准：
        只有多配置生成器会写该变量，单配置生成器写 ``CMAKE_BUILD_TYPE``。

        Args:
            build_dir (str): 构建目录。

        Returns:
            bool: 多配置生成器返回 True。
        """
        cache = os.path.join(build_dir, "CMakeCache.txt")
        try:
            with open(cache, "r", encoding="utf-8",
                      errors="replace") as stream:
                for line in stream:
                    if line.startswith("CMAKE_CONFIGURATION_TYPES:"):
                        return True
        except OSError:
            pass
        return False

    def _cmake_build_command(self, cmake, build_dir, multi_config, version):
        """构造 ``cmake --build`` 命令。

        并行度统一用 ``--parallel``：Makefile/Ninja 生成器会转成 ``-jN``，
        MSBuild 转成 ``/m:N``，因此 POSIX 与 Windows 的所有生成器通用。
        旧版 CMake（< 3.12）没有该参数；此时不再替原生生成器猜 ``-jN``，
        避免 nmake/MSBuild 直接失败。多配置生成器需要 ``--config Release``，
        否则构建/安装的是 Debug 配置。

        Args:
            cmake (str): cmake 命令路径。
            build_dir (str): 构建目录。
            multi_config (bool): 是否多配置生成器。
            version (tuple[int, int] or None): cmake 版本。

        Returns:
            list[str]: 传给子进程的命令行。
        """
        command = [cmake, "--build", build_dir]
        if multi_config:
            command.extend(["--config", CMAKE_BUILD_CONFIG])
        old_cmake = (version is not None
                     and version < CMAKE_PARALLEL_VERSION)
        if old_cmake:
            # 老 CMake 不支持 --parallel；不再替原生生成器猜 -j，避免把
            # -j 透传给 nmake/MSBuild。需要并行时由用户 make_args 显式提供。
            extra = self._cmake_make_args()
            if extra:
                command.extend(["--"] + extra)
        else:
            command.extend(["--parallel", str(self.jobs)])
            extra = self._cmake_make_args()
            if extra:
                command.extend(["--"] + extra)
        return command

    def _cross_enabled(self):
        """当前构建是否使用 ``[cross]`` 段。

        Returns:
            bool: 使用 ``[cross]`` 时返回 True。
        """
        return self.config.get_bool("cross", "enabled")

    def _staging_file_count(self):
        """统计 staging 中的文件数（不含目录）。

        用于 install 前后对比：install 报成功但文件数没增加，说明安装规则
        没有真正落到 staging（生成器/工程异常），此时必须告警并回退，不能
        静默打出残缺包。

        Returns:
            int: staging 中的文件数。
        """
        root = self.stager.root
        if not os.path.isdir(root):
            return 0
        count = 0
        for _base, _dirs, files in os.walk(root):
            count += len(files)
        return count

    def _build_cmake(self):
        """执行 CMake 配置、构建和安装。

        安装阶段由 ``[build] install`` 控制：

        - ``auto``（默认）：构建后探测构建系统是否真的有 install 目标；
          有则用 ``cmake --install --prefix`` 覆盖前缀，没有则跳过安装直接
          收构建产物。
        - ``true``：现代 CMake（>= 3.15）用 ``cmake --install --prefix``
          安装；旧版 CMake 在 configure 阶段固定前缀并走
          ``cmake --build --target install``。安装失败或 staging 缺少主程序
          时报错，不回退。
        - ``false``：不传默认前缀、不执行安装，直接把构建产物收进 staging；
          适合没有安装规则、或不想把子工程 ``install()`` 产物带进包的项目。

        Raises:
            ConfigError: cmake 不可用，或 ``[build] install`` 取值非法。
            PackError: CMake 配置、构建或安装失败。
        """
        source = self.config.path_value("build", "source", ".")
        build_dir = self.config.path_value("build", "build_dir", "build")
        ensure_dir(build_dir)
        cmake = self._require_tool(find_cmake(self.config), "cmake")
        version = self._cmake_version(cmake)
        mode = install_mode(self.config)
        prefix = resolve_install_prefix(self.config, self.stager.install_dir)
        # 版本无法解析时按现代 CMake 处理：此时 `_cmake_build_command` 也会
        # 使用 --parallel，保持同一判断，避免 version=None 触发旧版安装分支。
        modern_install = (version is None
                          or version >= CMAKE_INSTALL_PREFIX_VERSION)
        common = ["-DCMAKE_BUILD_TYPE=Release"]
        # 现代 CMake 在 --install 阶段用 --prefix 覆盖前缀，configure 阶段
        # 不传安装前缀，避免 configure_package_config_file() 对根前缀报错。
        # 旧 CMake 只能在 configure 阶段固定前缀，因此仅对旧版 true 模式传。
        configure_prefix = ("" if modern_install
                            else self._old_cmake_configure_prefix(mode, prefix))
        if configure_prefix:
            common.append("-DCMAKE_INSTALL_PREFIX=" + configure_prefix)
        user_args = split_args(self.config.get("build", "cmake_args"))
        qt_prefix = self.config.path_value("qt", "prefix", "")
        if qt_prefix and not _has_cmake_define(user_args, "CMAKE_PREFIX_PATH"):
            common.append("-DCMAKE_PREFIX_PATH=" + qt_prefix)
        if self._cross_enabled():
            toolchain = self.config.path_value("cross", "toolchain", "")
            sysroot = self.config.path_value("cross", "sysroot", "")
            if toolchain:
                common.append("-DCMAKE_TOOLCHAIN_FILE=" + toolchain)
            if sysroot:
                common.append("-DCMAKE_SYSROOT=" + sysroot)
        if version is not None and version < CMAKE_S_B_VERSION:
            configure_command = [cmake, source] + common + user_args
        else:
            configure_command = ([cmake, "-S", source, "-B", build_dir] +
                                 common + user_args)
        # 旧版 CMake 的 `cmake <source>` 在当前目录生成缓存，必须显式进入
        # build_dir；现代 `-S/-B` 不受 cwd 影响，统一传入更安全。
        rc, _ = run(configure_command, cwd=build_dir, check=False)
        if rc != 0:
            raise PackError(self._configure_failure_message(
                rc, configure_prefix))
        multi_config = self._multi_config(build_dir)
        run(self._cmake_build_command(
            cmake, build_dir, multi_config, version))
        if mode == "false":
            log("install skipped ([build] install = false)")
            self._fallback_binary(build_dir)
            return
        if mode == "auto":
            available = self._install_target_available(build_dir)
            if available is not True:
                self._skip_auto_install(available, build_dir)
                return
            if not modern_install:
                warn("cmake %s cannot override the install prefix; skipping "
                     "install ([build] install = true requires installation)"
                     % ".".join(str(part) for part in version))
                self._fallback_binary(build_dir)
                return
        if modern_install:
            install_command = [cmake, "--install", build_dir]
            if prefix:
                install_command.extend(["--prefix", prefix])
            if multi_config:
                install_command.extend(["--config", CMAKE_BUILD_CONFIG])
        else:
            install_command = [cmake, "--build", build_dir,
                               "--target", "install"]
            if multi_config:
                install_command.extend(["--config", CMAKE_BUILD_CONFIG])
        before = self._staging_file_count()
        rc, _ = run(install_command,
                    env={"DESTDIR": self.stager.root}, check=False)
        if rc != 0:
            self._install_failed("cmake install failed", build_dir)
        elif self._staging_file_count() <= before:
            self._install_failed(
                "cmake install reported success but installed nothing into "
                "staging", build_dir)

    def _install_failed(self, message, build_dir):
        """处理安装失败：``true`` 严格失败，``auto`` 告警回退。

        Args:
            message (str): 安装失败原因。
            build_dir (str): 构建目录。

        Raises:
            PackError: ``[build] install = true`` 时安装失败不可回退。
        """
        if install_mode(self.config) == "true":
            raise PackError(
                "%s；[build] install = true 要求安装成功，请修复安装规则，"
                "或改用 install = auto/false" % message)
        warn("%s；回退构建产物" % message)
        self._fallback_binary(build_dir)

    def _old_cmake_configure_prefix(self, mode, prefix):
        """旧版 CMake 在 configure 阶段使用的安装前缀。

        旧版没有 ``cmake --install --prefix``，只有 ``install = true`` 需要
        在 configure 阶段固定前缀；``auto`` 在旧版上会跳过安装，``false``
        根本不安装。

        Args:
            mode (str): ``[build] install`` 归一化后的值。
            prefix (str): 解析后的安装前缀。

        Returns:
            str: 要传给 ``-DCMAKE_INSTALL_PREFIX`` 的值；空字符串表示不传。
        """
        return prefix if mode == "true" else ""

    def _configure_failure_message(self, returncode, prefix):
        """为 configure 失败补充可操作提示。

        只有旧版 CMake 的 ``install = true`` 会在 configure 阶段传前缀；
        现代 CMake 使用 ``--install --prefix``，此时 ``prefix`` 为空。根前缀
        ``/`` 仍可能让旧版工程的 install 规则在 configure 阶段出错，因此保留
        一条针对根前缀的提示。

        Args:
            returncode (int): configure 的返回码。
            prefix (str): 本次 configure 阶段使用的安装前缀；空字符串表示
                现代 CMake 未在 configure 阶段传前缀。

        Returns:
            str: 面向用户的错误信息。
        """
        hint = ""
        if prefix == "/":
            hint = (" (hint: [build] install_prefix is '/'; if the project "
                    "generates CMake package configs, set [build] install = "
                    "false or a real [build] install_prefix)")
        return "cmake configure failed (%s)%s" % (returncode, hint)

    def _install_target_available(self, build_dir):
        """探测构建系统是否生成 install 目标。

        Ninja 与 Makefile 生成器只在存在安装规则时才产出 install 目标：
        ``build.ninja`` 里是 ``build install: ...``，Makefile 里是
        ``install: ...``；Visual Studio 生成器对应 ``INSTALL.vcxproj``。
        其它生成器无法静态判定，返回 None 交给调用方保守处理。

        Args:
            build_dir (str): 构建目录。

        Returns:
            bool or None: True 有、False 没有、None 无法判定。
        """
        ninja_file = os.path.join(build_dir, "build.ninja")
        if os.path.isfile(ninja_file):
            return _file_has_prefix_line(ninja_file, "build install:")
        makefile = os.path.join(build_dir, "Makefile")
        if os.path.isfile(makefile):
            return _file_has_prefix_line(makefile, "install:")
        if os.path.isfile(os.path.join(build_dir, "INSTALL.vcxproj")):
            return True
        return None

    def _qmake_install_rules(self, build_dir):
        """检查 qmake Makefile 是否包含实际的安装 recipe。

        qmake 总会生成 ``install:`` 目标；有 ``INSTALLS`` 时，真正的安装命令
        通常挂在 ``install_target`` / ``install_*`` 目标下，``install`` 只
        依赖这些目标。因此不能只看 ``install:`` 是否存在或它本身是否有
        recipe，而要检查 ``install`` 以及 ``install_*`` 目标下的 recipe。

        Args:
            build_dir (str): 构建目录。

        Returns:
            bool: 存在安装 recipe 时返回 True；没有安装规则时返回 False。
        """
        makefile = os.path.join(build_dir, "Makefile")
        if not os.path.isfile(makefile):
            return False
        current_install_target = False
        try:
            with open(makefile, "r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    if not line.startswith((" ", "\t")):
                        header = line.split(":", 1)
                        name = header[0].strip() if len(header) == 2 else ""
                        current_install_target = (
                            name == "install" or name.startswith("install_"))
                        continue
                    if not current_install_target:
                        continue
                    stripped = line.strip()
                    if stripped and not stripped.startswith("#"):
                        return True
        except OSError:
            return False
        return False

    def _skip_auto_install(self, available, build_dir):
        """``auto`` 模式下跳过安装并收构建产物。

        Args:
            available (bool or None): 探测结果。
            build_dir (str): 构建目录。
        """
        if available is False:
            log("no install target in the build system; copying the build "
                "output instead ([build] install = auto)")
        else:
            warn("cannot detect an install target for this generator; "
                 "skipping install and copying the build output "
                 "(set [build] install = true to require installation)")
        self._fallback_binary(build_dir)


    def _build_qmake(self):
        """执行 qmake 生成、构建和安装。

        ``[build] install`` 同样生效：

        - ``auto``：检测 Makefile 的 install 目标是否含实际安装命令；
          没有则收构建产物。
        - ``true``：必须执行安装，失败或 staging 缺少主程序时报错。
        - ``false``：跳过安装，直接收构建产物。

        Raises:
            ConfigError: qmake/make 不可用，或 ``.pro`` 无法确定。
            PackError: 构建失败，或 ``install = true`` 时安装失败。
        """
        source = self.config.path_value("build", "source", ".")
        build_dir = self.config.path_value("build", "build_dir", "build")
        ensure_dir(build_dir)
        project = qmake_project_file(self.config, source)
        qmake = self._require_tool(find_qmake(self.config), "qmake")
        command = [qmake, "-o", os.path.join(build_dir, "Makefile"), project]
        # [cross] 段只在 cross.enabled=true 时生效；Windows 上启用交叉
        # 编译会在预检阶段被拒绝。
        if self._cross_enabled():
            spec = self.config.get("cross", "qmake_spec")
            if spec:
                command[1:1] = ["-spec", spec]
        run(command)
        make = self._require_tool(find_make(self.config), "make")
        make_args = self._make_args(make)
        run([make, "-C", build_dir] + make_args)
        mode = install_mode(self.config)
        if mode == "false":
            log("install skipped ([build] install = false)")
            self._fallback_binary(build_dir)
            return
        if mode == "auto":
            if not self._qmake_install_rules(build_dir):
                log("no qmake install rules; copying the build output instead "
                    "([build] install = auto)")
                self._fallback_binary(build_dir)
                return
        rc, _ = run([make, "-C", build_dir, "install"],
                    env={"INSTALL_ROOT": self.stager.root}, check=False)
        if rc != 0:
            self._install_failed("qmake install failed", build_dir)

    def _fallback_binary(self, build_dir):
        """安装规则缺失或失败时，从构建目录复制可执行文件。

        Windows 上目标名自动补 ``.exe``；复制后保留源文件名，
        这样 ``real-esrguisoft`` 这类工程（无 install 规则）也能打出
        可直接运行的包。

        Args:
            build_dir (str): 构建目录。

        Returns:
            str: 暂存目录中的可执行文件路径。

        Raises:
            PackError: 构建目录中找不到可执行文件。
        """
        target = self._target_name()
        names = [target]
        if host.is_windows() and not target.lower().endswith(".exe"):
            names.append(target + ".exe")
        candidates = [os.path.join(build_dir, name) for name in names]
        candidates.extend(
            os.path.join(build_dir, "bin", name) for name in names)
        for candidate in candidates:
            if os.path.isfile(candidate):
                destination = os.path.join(
                    self.stager.app_dir, os.path.basename(candidate))
                copy_file(candidate, destination)
                return destination
        found = find_executables(build_dir)
        if not found:
            raise PackError("no executable found under %s" % build_dir)
        destination = os.path.join(
            self.stager.app_dir, os.path.basename(found[0]))
        copy_file(found[0], destination)
        return destination
