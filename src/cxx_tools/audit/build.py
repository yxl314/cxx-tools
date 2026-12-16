# -*- coding: utf-8 -*-
"""CMake/qmake 构建适配、编译数据库生成/复用、ASan/UBSan/Debug 构建和产物输出。"""

from dataclasses import dataclass, field
from pathlib import Path
import os
import shutil
from shutil import which

from .rules import SANITIZER_KINDS
from .compilers import (clang_only_sanitizer_flags, is_clang_family,
                        is_gcc_family)
from .config.model import Config, build_section
from .config.validate import check_artifact_file, check_build_dir
from .errors import BuildError
from ..common import host
from ..common.compile_db.constants import DB_FILENAME
from ..common.compile_db.database import (describe_db_problems, load_entries,
                                          validate_database, write_database)
from ..common.compile_db.entries import entry_arguments, entry_directory
from ..common.compile_db.generate import (DatabaseGenerator,
                                          GenerationOutcome, GeneratorFailure,
                                          StepOutcome, bear_command,
                                          cmake_configure_command,
                                          compiledb_dry_run_command,
                                          generate_native_database,
                                          qmake_configure_command,
                                          run_database_generators)
from ..common.compile_db.staleness import (check_staleness, format_staleness)
from ..common.buildtools import jobs_args
from ..common.errors import ConfigError
from ..common.pathmatch import ExcludeMatcher
from ..common.paths import EXECUTABLE_BITS, ensure_dir, find_executable
from ..common.process import CommandResult, run_command
from .sources import iter_sources
from ..common.compile_db.generate import make_tool_name


def _cc_from_cxx(cxx: str) -> str:
    """从 C++ 编译器推导对应的 C 编译器命令。

    Args:
        cxx (str): C++ 编译器路径或命令名。

    Returns:
        str: 对应的 C 编译器；无法对应时原样返回。
    """
    for cxx_name, cc_name in (("clang++", "clang"), ("g++", "gcc"),
                              ("c++", "cc")):
        index = cxx.rfind(cxx_name)
        if index >= 0:
            return cxx[:index] + cc_name + cxx[index + len(cxx_name):]
    return cxx


# 编译参数里的头文件目录开关（与 common.compile_db 的校验口径一致）。
_INCLUDE_ARGUMENT_PREFIXES = ("-I", "-isystem", "-iquote", "-idirafter")


def _iter_include_arguments(arguments):
    """遍历编译参数里的头文件目录开关。

    同时支持分开写（``-I dir``）与粘连写（``-Idir``），以及
    ``-isystem``/``-iquote``/``-idirafter``。

    Args:
        arguments (list): 编译命令参数列表。

    Yields:
        tuple[int, int, str]: ``(起始下标, 结束下标, 目录原始值)``；结束下标
        不含在内，调用方可据此删除该开关（连同值）。
    """
    index = 0
    total = len(arguments)
    while index < total:
        argument = arguments[index]
        if (isinstance(argument, str)
                and argument in _INCLUDE_ARGUMENT_PREFIXES
                and index + 1 < total):
            yield index, index + 2, arguments[index + 1]
            index += 2
            continue
        if isinstance(argument, str):
            for prefix in _INCLUDE_ARGUMENT_PREFIXES:
                if argument.startswith(prefix) and len(argument) > len(prefix):
                    yield index, index + 1, argument[len(prefix):]
                    break
        index += 1


def _drop_missing_external_include_dirs(path: Path, root: Path) -> list[str]:
    """剔除数据库里"项目根之外且不存在"的头文件目录参数（原地重写）。

    自动生成的编译数据库可能带上不存在的项目外 ``-I``：Windows 上 qmake 的
    win32-g++ mkspec 在 ``VULKAN_SDK`` 未设置时把 ``QMAKE_INCDIR_VULKAN``
    展开成 ``/include``（解析为 ``C:\\include``），进入 INCPATH 后写进数据库。
    clang/clang-tidy 对不存在的 ``-I`` 只会忽略，但健全性校验会把它当成整份
    数据库损坏而拒绝——生成路径下先剔除这类条目再校验，工具自己的清洗链就能
    继续工作。项目根内不存在的目录保留（多半是项目配置问题，应由校验报出）。

    只改写命中的条目；``command`` 字符串形态改写为 ``arguments`` 列表（参数
    边界不会丢失）。

    Args:
        path (Path): compile_commands.json 路径（命中时会被原地重写）。
        root (Path): 项目根目录。

    Returns:
        list[str]: 被剔除的目录（去重、保留原始写法）；没有改动时为空列表。
    """
    entries = load_entries(path)
    if entries is None:
        return []
    try:
        root_resolved = Path(root).resolve()
    except (OSError, ValueError):
        # 数据库里的路径来自外部工具，可能含 NUL 等非法字符（ValueError）：
        # 这类条目按"无法解析"处理，交给校验层报出，不能让 traceback 穿透。
        root_resolved = Path(root)
    removed: list[str] = []
    seen: set[str] = set()
    changed = False
    prepared: list = []
    for entry in entries:
        if not isinstance(entry, dict):
            prepared.append(entry)
            continue
        arguments = entry_arguments(entry)
        if arguments is None:
            prepared.append(entry)
            continue
        base = entry_directory(entry, path)
        drops: list[tuple[int, int]] = []
        for start, end, value in _iter_include_arguments(arguments):
            candidate = Path(str(value))
            if not candidate.is_absolute():
                candidate = base / candidate
            try:
                resolved = candidate.resolve()
            except (OSError, ValueError):
                # 含 NUL 等非法字符的 -I 值无法解析（ValueError）：按"无法
                # 证明是项目内目录"处理，由上一步剔除，避免 traceback。
                resolved = candidate
            if resolved.is_dir():
                continue
            try:
                resolved.relative_to(root_resolved)
            except ValueError:
                drops.append((start, end))
                sample = str(candidate)
                if sample not in seen:
                    seen.add(sample)
                    removed.append(sample)
        if not drops:
            prepared.append(entry)
            continue
        changed = True
        dropped_indexes = {index for start, end in drops
                           for index in range(start, end)}
        cleaned = [item for index, item in enumerate(arguments)
                   if index not in dropped_indexes]
        copied = dict(entry)
        copied.pop("command", None)
        copied["arguments"] = cleaned
        prepared.append(copied)
    if changed:
        write_database(path, prepared)
    return removed


def describe_compile_db_problems(path: Path, problems: list[str]) -> str:
    """生成显式编译数据库校验失败的错误文案。

    在公共 ``describe_db_problems`` 的通用修复建议上补充 Windows Qt/qmake
    的 VULKAN_SDK 常见来源说明（显式数据库保持严格校验，但错误信息要能指向
    真实原因与"交给自动路径清洗"的可操作解法）。

    Args:
        path (Path): 校验失败的数据库路径。
        problems (list[str]): ``validate_database`` 返回的问题列表。

    Returns:
        str: 多行错误信息。
    """
    message = describe_db_problems(path, problems)
    if any("目录不存在" in item for item in problems):
        message += (
            "\n  - 若该数据库由 Windows Qt/qmake 工程生成：Qt mkspec 在未设置 "
            "VULKAN_SDK 时会把 $$(VULKAN_SDK)/include 展开成 /include"
            "（即 C:\\include）；设置 VULKAN_SDK，或删除 "
            "tidy.compile_commands 交给自动生成路径（自动路径会剔除项目根外"
            "不存在的 -I）。")
    return message


def _ubsan_sanitizer_flags(checks: list[str]) -> list[str]:
    """把 UBSan 检查组拼成编译/链接开关。

    UBSan 的检查组是编译期 ``-fsanitize=`` 参数，不是运行期开关；编译和链接
    必须使用同一组值，否则可能出现"编译插桩但链接缺运行期"或反向不一致。
    因此这里只保留一份拼装逻辑，由 :meth:`Builder.run_build` 同时用于
    cxxflags 与 ldflags。

    Args:
        checks (list[str]): 已校验的 UBSan 组名。

    Returns:
        list[str]: 形如 ``["-fsanitize=undefined,integer"]``；空列表返回空。
    """
    if not checks:
        return []
    return ["-fsanitize=" + ",".join(checks)]


def _require_compatible_sanitizer_flags(compiler: str, section: str,
                                         flags: list[str],
                                         ldflags: list[str],
                                         checks: tuple[str, ...] = ()) -> None:
    """运行期二次防御：gcc 系编译器带 clang 专属 sanitizer 参数时提前报错。

    预检（:func:`cxx_tools.audit.toolchain.require_build_env`）已用同一份判定
    拦下这种配置；绕过预检直接调用构建器时也给出可操作错误，而不是把 cmake
    的 ``unrecognized command-line option`` 原样抛出来。

    Args:
        compiler (str): 配置的 C++ 编译器。
        section (str): ``asan``/``ubsan``/``debug``。
        flags (list[str]): 编译参数。
        ldflags (list[str]): 链接参数。
        checks (tuple[str, ...]): UBSan 检查组（仅 ``ubsan`` 需要）。

    Raises:
        BuildError: 编译器不支持配置里的 clang 专属 sanitizer 参数或检查组。
    """
    bad = clang_only_sanitizer_flags(compiler, list(flags) + list(ldflags))
    if bad:
        raise BuildError(
            "{0}.compiler={1!r} 不支持 clang 专属 sanitizer 参数：{2}；"
            "请改用 clang 系编译器，或从 {0}.cxxflags/ldflags 删除这些参数"
            .format(section, compiler, ", ".join(bad)))
    if section == "ubsan" and is_gcc_family(compiler):
        unsupported = [check for check in checks if check != "undefined"]
        if unsupported:
            raise BuildError(
                "ubsan.compiler={0!r} 不支持检查组 {1}；g++/gcc 只支持 "
                "checks = [\"undefined\"]，其余组需要 clang 系编译器".format(
                    compiler, ", ".join(unsupported)))


@dataclass
class BuildStep:
    """构建过程中的一条命令记录（报告用）。

    Attributes:
        label (str): 阶段说明，例如 ``cmake 配置（asan 测试）``。
        cwd (Path): 命令的工作目录。
        result (CommandResult): 命令执行结果。
    """

    label: str
    cwd: Path
    result: CommandResult


@dataclass
class TestBuildResult:
    """一次测试变体构建的记录，供测试运行报告使用。

    Attributes:
        build_dir (Path): 测试程序产出所在的构建目录。
        layout (str): ``main``（测试集成在主工程）或 ``test_project``。
        build_system (str): 实际使用的构建系统（``cmake`` 或 ``qmake``）。
        project_file (Path): 实际使用的构建入口文件。
        steps (list[BuildStep]): 构建各阶段执行的命令（configure/build）。
        compiler (str): 实际传给构建系统的 C++ 编译器。
    """

    build_dir: Path
    layout: str
    build_system: str
    project_file: Path
    steps: list[BuildStep] = field(default_factory=list)
    compiler: str = ""


def _project_script_patterns(build_system: str) -> tuple[str, ...]:
    """返回构建入口/工程脚本的文件名模式。

    Args:
        build_system (str): ``cmake`` 或 ``qmake``。

    Returns:
        tuple[str, ...]: 需要参与新鲜度比对的 glob 模式。
    """
    if build_system == "qmake":
        return ("*.pro", "*.pri", "*.prf")
    return ("CMakeLists.txt", "*.cmake")


def _skipped_dirs(cfg: Config) -> tuple[Path, ...]:
    """返回不参与新鲜度扫描的目录（排除项与各构建目录）。

    ``[test_project]`` 的构建目录同样是构建产物（其下 ``asan``/``ubsan``
    子目录由 ``_is_under_skipped`` 按父目录覆盖）；不排除它会让测试工程构建
    出的自动生成 ``*.cmake`` 被当成项目输入文件，编译数据库每次都被判过期。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        tuple[Path, ...]: 绝对目录路径。
    """
    # 各 build_dir 在配置解析阶段已经解析成绝对路径（config.parse._path），
    # 这里不重复解析。
    dirs = [cfg.project.build_dir, cfg.asan.build_dir,
            cfg.ubsan.build_dir, cfg.debug.build_dir]
    if cfg.test_project is not None:
        dirs.append(cfg.test_project.build_dir)
    return tuple(dirs)


def _is_under_skipped(path: Path, skipped: tuple[Path, ...]) -> bool:
    """判断路径是否落在被跳过的目录下。

    Args:
        path (Path): 待判断路径。
        skipped (tuple[Path, ...]): 被跳过的目录。

    Returns:
        bool: 落在任一被跳过目录下时返回 True。
    """
    for directory in skipped:
        if path == directory or directory in path.parents:
            return True
    return False


def project_input_files(cfg: Config) -> list[Path]:
    """收集判断编译数据库新鲜度要对比的项目文件。

    包含构建入口（``project.project_file``）、构建系统脚本（qmake 的
    ``*.pro``/``*.pri``/``*.prf``，CMake 的 ``CMakeLists.txt``/``*.cmake``）
    与源码清单。构建目录和 ``project.excludes`` 下的文件不参与比对。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        list[Path]: 去重后的项目输入文件。
    """
    root = cfg.project.root
    skipped = _skipped_dirs(cfg)
    excluded = ExcludeMatcher(root, cfg.project.excludes)
    candidates: list[Path] = []
    project_file = root / cfg.project.project_file
    if project_file.is_file():
        candidates.append(project_file)
    for pattern in _project_script_patterns(cfg.project.build_system):
        for path in root.rglob(pattern):
            if (path.is_file() and not _is_under_skipped(path, skipped)
                    and not excluded.matches(path)):
                candidates.append(path)
    candidates.extend(
        iter_sources(root, cfg.project.sources, cfg.project.excludes))
    result: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return result


class Builder:
    """根据配置执行 CMake/qmake 构建。"""

    def __init__(self, cfg: Config):
        """保存配置并确定项目根目录。

        Args:
            cfg (Config): 完整配置对象。
        """
        self.cfg = cfg
        self.root = cfg.project.root
        # 编译数据库的校验/回退/新鲜度提示：不是构建错误，但需要写进 tidy
        # 报告让用户看见（例如"已回退到内置 make -n 解析器"）。
        self.compile_db_notes: list[str] = []
        # 构建阶段的适配提示（例如 Windows qmake 自动改用 g++），写进构建
        # 检查结果的 ``details``，避免"实际用的编译器与配置不同"被静默吞掉。
        self.build_notes: list[str] = []

    def _require_build_dir(self, build_dir: Path, label: str) -> None:
        """建目录之前校验构建目录不会写到项目根或项目根之外。

        Args:
            build_dir (Path): 本次构建使用的目录。
            label (str): 错误信息里的配置项名，例如 ``asan.build_dir``。

        Raises:
            BuildError: 构建目录越界；把配置校验错误转换成构建错误，供
                强制运行检查/直接调用构建器的路径兜底。
        """
        try:
            check_build_dir(self.root, build_dir, label)
        except ConfigError as exc:
            raise BuildError(str(exc)) from exc

    def _run(self, command, cwd=None, env=None, timeout=None):
        """执行外部命令，并统一带上 ``project.timeout_sec`` 超时。

        构建工具（cmake/make/qmake/bear/compiledb）挂起时不能把 audit 永久
        卡住：超时按公共层约定返回退出码 124，构建阶段随即失败（构建变体不
        写报告文件，失败输出进 ``details``）。调用方显式给出 ``timeout`` 时
        以调用方为准。

        Args:
            command (list[str]): 命令及参数。
            cwd (Path | None): 工作目录。
            env (dict | None): 环境变量。
            timeout (int | None): 超时秒数；None 表示用配置里的默认值。

        Returns:
            CommandResult: 命令执行结果。
        """
        if timeout is None:
            timeout = self.cfg.project.timeout_sec
        kwargs = {"cwd": cwd, "timeout": timeout}
        if env is not None:
            kwargs["env"] = env
        return run_command(command, **kwargs)

    def _validate_generated_database(self, path: Path) -> list[str]:
        """校验自动生成的编译数据库，先剔除项目根外不存在的头文件目录。

        qmake 在 Windows 上可能把 Qt mkspec 里未设置的 ``VULKAN_SDK`` 展开成
        ``-I/include``（解析为 ``C:\\include``）；clang-tidy 会忽略不存在的
        ``-I``，但校验层会判整份数据库无效。生成路径下先清洗再校验，让工具
        自己的容错链生效；剔除动作作为提示写进报告。

        Args:
            path (Path): 待校验的 compile_commands.json。

        Returns:
            list[str]: 校验问题列表；空列表表示通过。
        """
        removed = _drop_missing_external_include_dirs(path, self.root)
        if removed:
            self.compile_db_notes.append(
                "WARNING: 自动生成的编译数据库含不存在的项目根外头文件目录"
                "（可能来自 qmake mkspec，如未设置 VULKAN_SDK 时的 -I/include），"
                "已剔除：{0}".format("、".join(removed)))
        return validate_database(path)

    def _qmake_xspec(self) -> str | None:
        """查询 qmake 的 mkspec 名（如 ``win32-g++``）。

        用于判断 Windows 上 qmake 是否会注入 GCC 专属参数。查询失败时返回
        None，由调用方按"无法确认"处理。

        Returns:
            str | None: mkspec 名；查询失败时为 None。
        """
        result = self._run(
            [self.cfg.project.qmake, "-query", "QMAKE_XSPEC"], cwd=self.root)
        if not result.ok:
            return None
        for line in (result.stdout or result.output or "").splitlines():
            text = line.strip()
            if not text:
                continue
            if text.upper().startswith("QMAKE_XSPEC:"):
                return text.split(":", 1)[1].strip()
            return text
        return None

    def _qmake_effective_compiler(self, compiler: str) -> str:
        """返回 Windows qmake 实际可用的编译器，必要时把 clang 换成 g++。

        Windows 上 qmake 默认用 win32-g++ mkspec，会给编译命令注入
        ``-fno-keep-inline-dllexport`` 等 GCC 专属参数；``QMAKE_CXX=clang++``
        时 clang 直接报 ``unknown argument``，debug/asan 构建必失败。这里在
        mkspec 确认是 GCC 系时自动改用 g++（可用时），并把适配原因写进构建
        检查结果的 ``details``；g++ 也不可用时给出可操作的构建错误。非 GCC
        mkspec（例如 ``win32-clang-msvc``）保持用户配置的编译器。

        Args:
            compiler (str): 配置的 C++ 编译器；空串表示不指定。

        Returns:
            str: 实际传给 qmake 的编译器。

        Raises:
            BuildError: Windows qmake + clang 且找不到 g++ 时。
        """
        if (not compiler or not host.is_windows()
                or not is_clang_family(compiler)):
            return compiler
        spec = self._qmake_xspec()
        if spec is not None and not spec.lower().startswith("win32-g++"):
            # 非 GCC mkspec 不注入 GCC 专属参数，用户选择的 clang 可能可用。
            return compiler
        fallback = which("g++")
        if fallback is None:
            raise BuildError(
                "Windows 上 qmake 使用 win32-g++ mkspec 时会注入 GCC 专属参数"
                "（如 -fno-keep-inline-dllexport），clang 系列编译器会报 "
                "unknown argument，当前 compiler={0!r} 无法用于 qmake 构建。"
                "请安装 g++ 并设置 [debug].compiler = \"g++\"，或改用 "
                "build_system = \"cmake\"。".format(compiler))
        self.build_notes.append(
            "Windows qmake 的 win32-g++ mkspec 会注入 GCC 专属参数，clang "
            "系列编译器无法直接使用；已自动改用 g++（{0}）".format(fallback))
        return fallback

    def _cmake_configure(self, build_dir: Path, flags: list[str], ldflags: list[str],
                         extra: list[str] | None = None,
                         compiler: str = "",
                         root: Path | None = None) -> CommandResult:
        """生成 CMake 构建目录（构建检查与测试构建）。

        Args:
            build_dir (Path): 构建目录。
            flags (list[str]): C++ 编译参数。
            ldflags (list[str]): 链接参数。
            extra (list[str] | None): 额外 cmake 参数。
            compiler (str): C++ 编译器路径。
            root (Path | None): 工程源码根目录；None 表示主工程根目录。

        Returns:
            CommandResult: cmake configure 结果。
        """
        ensure_dir(build_dir)
        source_root = root or self.root
        command = cmake_configure_command(
            "cmake", source_root, build_dir, extra=extra or (),
            export_commands=False, build_type="Debug",
            compiler=compiler, flags=flags, ldflags=ldflags)
        return self._run(command, cwd=source_root)

    def _cmake_build(self, build_dir: Path, target: str,
                     root: Path | None = None) -> CommandResult:
        """执行 CMake 构建。

        Args:
            build_dir (Path): 构建目录。
            target (str): 构建 target；空串表示构建全部目标（测试集成主工程
                时用）。
            root (Path | None): 命令工作目录；None 表示主工程根目录。独立测试
                工程用它自己的源码根目录，报告里的 cwd 与实际执行一致。
        """
        cmd = ["cmake", "--build", str(build_dir), "-j", str(self.cfg.project.jobs)]
        if target:
            cmd.extend(["--target", target])
        return self._run(cmd, cwd=root or self.root)

    def _qmake_configure(self, build_dir: Path, flags: list[str], ldflags: list[str],
                         extra: list[str] | None = None, compiler: str = "",
                         target: str | None = None, root: Path | None = None,
                         project_file: Path | None = None) -> CommandResult:
        """生成 qmake Makefile。

        Args:
            build_dir (Path): 构建目录。
            flags (list[str]): C++ 编译参数。
            ldflags (list[str]): 链接参数。
            extra (list[str] | None): 额外 qmake 参数。
            compiler (str): C++ 编译器，同时推导对应的 C 编译器。
            target (str | None): 构建产物名；None 表示 ``project.target``，
                空串表示沿用 .pro 的 TARGET（测试构建用）。
            root (Path | None): 工程源码根目录；None 表示主工程根目录。
            project_file (Path | None): 工程入口文件（绝对路径）；None 表示
                ``root`` 下的 ``project.project_file``。独立测试工程的入口
                在项目根之外无法从 ``root`` 拼出，必须显式传入。

        Returns:
            CommandResult: qmake configure 结果。
        """
        ensure_dir(build_dir)
        source_root = root or self.root
        project = (
            project_file or source_root / self.cfg.project.project_file
        ).resolve()
        if not project.is_file():
            raise BuildError(f"未找到 qmake 工程文件：{project}")
        arguments: list[str] = []
        if compiler:
            compiler = self._qmake_effective_compiler(compiler)
            arguments.append("QMAKE_CXX=" + compiler)
            arguments.append("QMAKE_CC=" + _cc_from_cxx(compiler))
            # sanitizer 运行时必须由编译器驱动链接；qmake 默认 LINK=g++，
            # 会把 clang 编译对象和 GCC libasan 混在一起，运行时报
            # "ASan runtime does not come first"。
            arguments.append("QMAKE_LINK=" + compiler)
        if flags:
            arguments.append("QMAKE_CXXFLAGS+=" + " ".join(flags))
        if ldflags:
            arguments.append("QMAKE_LFLAGS+=" + " ".join(ldflags))
        if target is None:
            target = self.cfg.project.target
        if target:
            # 产物名由 TARGET 决定；QMAKE_TARGET 只是 qmake 生成 Makefile 时的
            # 派生变量，命令行赋给它不会改可执行文件名。
            arguments.append("TARGET=" + target)
        if extra:
            arguments.extend(extra)
        return self._run(
            qmake_configure_command(
                self.cfg.project.qmake, project, arguments=arguments),
            cwd=build_dir)

    def _qmake_build(self, build_dir: Path) -> CommandResult:
        """执行 qmake 项目的 make。"""
        make = make_tool_name(self.cfg.tools.make)
        return self._run(
            [make] + jobs_args([], self.cfg.project.jobs, make),
            cwd=build_dir)

    def _generate_with_compiledb(self, build_dir: Path,
                                 compiledb: str) -> bool:
        """用 compiledb 当前 CLI 的 ``--no-build make`` 生成数据库。

        ``compiledb -n -f make -c <make>`` 不实际构建并覆盖旧数据库；失败后
        由外层回退到内置原生解析器。

        Args:
            build_dir (Path): 构建目录。
            compiledb (str): compiledb 可执行文件路径。

        Returns:
            bool: 生成成功返回 True。
        """
        make = make_tool_name(self.cfg.tools.make)
        path = build_dir / DB_FILENAME
        result = self._run(
            compiledb_dry_run_command(compiledb, make), cwd=build_dir)
        return result.ok and path.is_file()

    def _native_generator(self, build_dir: Path) -> DatabaseGenerator:
        """构造内置 ``make -n -B`` 解析器回退步骤。

        外部工具（尤其 compiledb）在非 ASCII 路径上会按非 UTF-8 解码，写出
        乱码数据库；这里直接把 make 干跑日志按 UTF-8 文本解析，不经过外部
        解码器。失败原因由 :meth:`_note_generation_failure` 翻译成提示。
        """
        make = which(make_tool_name(self.cfg.tools.make)) or make_tool_name(self.cfg.tools.make)

        def attempt() -> StepOutcome:
            """执行 make 干跑、解析并写盘。"""
            generated = generate_native_database(
                make, build_dir, self._run, root=self.root)
            return StepOutcome(
                ok=generated.ok, error=generated.error, detail=generated.detail,
                result=generated.result, entries=len(generated.entries))

        return DatabaseGenerator(
            name="内置 make -n 解析器", attempt=attempt,
            on_attempt=lambda: self.compile_db_notes.append(
                "回退到内置 make -n -B 解析器生成编译数据库"))

    def _note_generation_failure(self, failure: GeneratorFailure) -> None:
        """把生成器失败翻译成写进 tidy 报告的提示（失败不致命，继续回退）。"""
        if failure.error == "invalid":
            self.compile_db_notes.append(
                "{0} 生成的编译数据库校验未通过：{1}".format(
                    failure.generator, failure.detail))
            return
        if failure.generator == "cmake" and failure.error == "missing":
            self.compile_db_notes.append("cmake 没有生成 compile_commands.json")
            return
        if failure.generator != "内置 make -n 解析器":
            return
        if failure.error == "command":
            self.compile_db_notes.append(
                "make -n -B 失败，无法用内置解析器生成编译数据库："
                + (failure.detail or "（无输出）"))
        elif failure.error == "empty":
            self.compile_db_notes.append(
                "make -n -B 输出里没有可解析的编译命令，无法生成编译数据库")
        elif failure.error == "write":
            self.compile_db_notes.append(
                "无法写出内置解析器生成的编译数据库：{0}".format(
                    failure.detail))

    def _note_generated(self, outcome: GenerationOutcome) -> None:
        """记录内置解析器成功生成数据库的提示。"""
        if outcome.generator == "内置 make -n 解析器":
            self.compile_db_notes.append(
                "已用内置 make -n -B 解析器重新生成编译数据库（{0} 条命令）"
                .format(outcome.entries))

    def _ensure_cmake_compile_db(self, build_dir: Path) -> Path:
        """用 CMake 导出编译数据库；导出不可用时回退到 make 日志解析。

        Args:
            build_dir (Path): 构建目录。

        Returns:
            Path: 可用的 compile_commands.json 路径。

        Raises:
            BuildError: configure 失败，或导出与回退都拿不到可用数据库。
        """
        ensure_dir(build_dir)
        command = cmake_configure_command(
            "cmake", self.root, build_dir, export_commands=True,
            build_type="Debug",
            extra=list(self.cfg.project.configure_args))

        def note_failure(failure: GeneratorFailure) -> None:
            """cmake configure 失败是构建错误，其余失败只记提示。"""
            if failure.generator == "cmake" and failure.error == "command":
                raise BuildError("cmake 配置失败：\n" + failure.detail)
            self._note_generation_failure(failure)

        outcome = run_database_generators(
            [DatabaseGenerator(name="cmake", command=tuple(command),
                               cwd=self.root),
             self._native_generator(build_dir)],
            build_dir, self._run,
            validate=self._validate_generated_database,
            discard_existing=True,
            on_failure=note_failure)
        if outcome.database is not None:
            self._note_generated(outcome)
            return outcome.database
        raise BuildError(
            "没有生成可用的 compile_commands.json：\n"
            + "\n".join("- " + note for note in self.compile_db_notes))

    def _ensure_qmake_compile_db(self, build_dir: Path) -> Path:
        """用 bear/compiledb 生成 qmake 编译数据库，失败时回退到 make 日志解析。

        Args:
            build_dir (Path): 构建目录。

        Returns:
            Path: 可用的 compile_commands.json 路径。

        Raises:
            BuildError: configure 失败，或所有生成方式都拿不到可用数据库。
        """
        result = self._qmake_configure(
            build_dir, [], [], extra=list(self.cfg.project.configure_args))
        if not result.ok:
            raise BuildError("qmake 配置失败：\n" + result.output)
        bear = which("bear")
        compiledb = which("compiledb")
        # 有 bear 时优先真实构建记录；失败再尝试 compiledb
        # （它可以用 make -n 干跑，不产生构建产物）。两者产出的数据库都要过
        # 健全性校验，坏数据库不能交给 clang-tidy。
        generators = []
        if bear is not None:
            make = which(make_tool_name(self.cfg.tools.make)) or make_tool_name(self.cfg.tools.make)
            generators.append(DatabaseGenerator(
                name="bear",
                command=tuple(bear_command(
                    bear, make,
                    make_arguments=["-B", "-j{0}".format(self.cfg.project.jobs)])),
                cwd=build_dir))
        if compiledb is not None:
            generators.append(DatabaseGenerator(
                name="compiledb",
                attempt=lambda: StepOutcome(
                    ok=self._generate_with_compiledb(build_dir, compiledb),
                    error="command")))
        if bear is None and compiledb is None:
            self.compile_db_notes.append(
                "qmake 编译数据库生成工具缺失（bear 与 compiledb 都不可用）")
        generators.append(self._native_generator(build_dir))
        # 先删旧文件：bear/compiledb 失败时不能把上一次的数据库当成这次
        # 的产物继续使用。
        outcome = run_database_generators(
            generators, build_dir, self._run,
            validate=self._validate_generated_database,
            discard_existing=True,
            on_failure=self._note_generation_failure)
        if outcome.database is not None:
            self._note_generated(outcome)
            return outcome.database
        raise BuildError(
            "qmake 编译数据库生成失败：\n"
            + "\n".join("- " + note for note in self.compile_db_notes))

    def _note_staleness(self, db_path: Path, regenerated: bool) -> None:
        """比对数据库新鲜度，过期时写入显著 WARNING 提示。

        Args:
            db_path (Path): 编译数据库路径。
            regenerated (bool): 是否已经/即将由工具重新生成。
        """
        if self.cfg.tidy.db_stale_policy == "ignore":
            return
        info = check_staleness(db_path, project_input_files(self.cfg))
        if not info.stale:
            return
        message = format_staleness(info, db_path)
        if regenerated:
            message += "；已按 db_stale_policy 重新生成"
        else:
            # 显式指定的数据库是用户资产，工具不擅自覆盖。
            message += ("；请重新生成该数据库（显式 tidy.compile_commands "
                        "不会自动重写）")
        self.compile_db_notes.append("WARNING: " + message)

    def _select_existing_compile_db(self, existing: Path) -> Path | None:
        """按 ``[tidy].db_stale_policy`` 决定是否复用既有自动数据库。

        Args:
            existing (Path): 构建目录下已有的 compile_commands.json。

        Returns:
            Path | None: 可复用的数据库路径；需要重新生成时返回 None。
        """
        if not existing.is_file():
            return None
        policy = self.cfg.tidy.db_stale_policy
        problems = self._validate_generated_database(existing)
        if problems:
            self.compile_db_notes.append(
                "现有 compile_commands.json 校验未通过，将重新生成：{0}".format(
                    "；".join(problems)))
            return None
        if policy == "ignore":
            self.compile_db_notes.append(
                "复用现有 compile_commands.json（db_stale_policy=ignore，"
                "不检查新鲜度）")
            return existing
        if policy == "regenerate":
            self.compile_db_notes.append(
                "db_stale_policy=regenerate：不复用现有 compile_commands.json，"
                "重新生成")
            return None
        info = check_staleness(existing, project_input_files(self.cfg))
        if info.stale:
            self.compile_db_notes.append(
                "WARNING: " + format_staleness(info, existing)
                + "；按 db_stale_policy=warn 重新生成")
            return None
        self.compile_db_notes.append(
            "复用现有 compile_commands.json（与项目文件同步）")
        return existing

    def ensure_compile_commands(self) -> Path:
        """确保并返回 compile_commands.json 路径。

        显式指定的数据库先做健全性校验（条目 file、-I/-isystem 目录、
        latin-1 乱码特征）与新鲜度检查；自动生成路径下，既有数据库与项目
        文件同步时直接复用，过期/损坏则重新生成（``db_stale_policy=warn``
        时输出显著 WARNING，``regenerate`` 时不复用，``ignore`` 时不检查
        新鲜度）。生成器（cmake/bear/compiledb）不可用或产物校验失败时回退
        到内置 ``make -n -B`` 解析器。

        Returns:
            Path: 可直接供 clang-tidy ``-p`` 使用的编译数据库文件路径。

        Raises:
            BuildError: 构建系统不支持、compile DB 未生成或校验失败。
        """
        self.compile_db_notes = []
        explicit = self.cfg.tidy.compile_commands
        if explicit:
            if not explicit.is_file():
                raise BuildError(f"未找到 compile_commands.json：{explicit}")
            problems = validate_database(explicit)
            if problems:
                raise BuildError(
                    describe_compile_db_problems(explicit, problems))
            self._note_staleness(explicit, regenerated=False)
            return explicit

        build_dir = self.cfg.project.build_dir
        self._require_build_dir(build_dir, "project.build_dir")
        reused = self._select_existing_compile_db(
            build_dir / DB_FILENAME)
        if reused is not None:
            return reused
        if self.cfg.project.build_system == "cmake":
            return self._ensure_cmake_compile_db(build_dir)
        if self.cfg.project.build_system == "qmake":
            return self._ensure_qmake_compile_db(build_dir)
        raise BuildError(f"不支持的 build_system：{self.cfg.project.build_system}")

    def _require_step_ok(self, step: BuildStep) -> None:
        """构建阶段失败时抛出带命令、目录与输出的 BuildError。

        Args:
            step (BuildStep): 该阶段命令的执行记录。

        Raises:
            BuildError: 命令返回码非 0；错误信息包含命令、目录与输出，
                报告里能直接看到失败原因。
        """
        if step.result.ok:
            return
        raise BuildError(
            "{0}失败（退出码 {1}）：\n命令: {2}\n目录: {3}\n{4}".format(
                step.label, step.result.returncode,
                " ".join(step.result.command), step.cwd,
                step.result.output or "（无输出）"))

    def _sanitizer_test_flags(self, kind: str) -> tuple[list[str], list[str], str]:
        """返回测试构建使用的 (cxxflags, ldflags, compiler)。

        与实际构建检查共用同一份配置段，避免"检查用一套参数、测试用另一套"
        的漂移；UBSan 的 sanitizer 组同时追加到编译与链接参数。

        Args:
            kind (str): ``asan`` 或 ``ubsan``。

        Returns:
            tuple: C++ 编译参数、链接参数、编译器。
        """
        if kind not in SANITIZER_KINDS:
            raise BuildError("未知的测试构建类型：{0}".format(kind))
        spec = build_section(self.cfg, kind)
        if kind == "asan":
            flags, ldflags = list(spec.cxxflags), list(spec.ldflags)
        else:
            sanitizer = _ubsan_sanitizer_flags(spec.checks)
            flags = list(spec.cxxflags) + sanitizer
            ldflags = list(spec.ldflags) + sanitizer
        _require_compatible_sanitizer_flags(
            spec.compiler, kind, flags, ldflags,
            tuple(spec.checks) if kind == "ubsan" else ())
        return flags, ldflags, spec.compiler

    def build_tests(self, kind: str) -> TestBuildResult:
        """构建某个 sanitizer 变体的 debug 测试目标。

        两种布局：

        - 测试集成主工程（没有 ``[test_project]``）：复用 ``[asan]``/``[ubsan]``
          的构建目录，构建**全部**目标，测试可执行文件是主工程构建产物；
        - 独立测试工程（有 ``[test_project]``）：用测试工程自己的入口与构建
          系统，构建到 ``test_project.build_dir/<kind>``。

        两种布局都用 Debug 构建，并同时带上对应 sanitizer 的编译与链接参数。

        Args:
            kind (str): ``asan`` 或 ``ubsan``。

        Returns:
            TestBuildResult: 构建目录、布局与各阶段命令记录。

        Raises:
            BuildError: 构建目录越界、配置缺失或任一构建阶段失败。
        """
        if kind not in SANITIZER_KINDS:
            raise BuildError("未知的测试构建类型：{0}".format(kind))
        spec = build_section(self.cfg, kind)
        flags, ldflags, compiler = self._sanitizer_test_flags(kind)
        test_project = self.cfg.test_project
        if test_project is None:
            build_dir = spec.build_dir
            self._require_build_dir(build_dir, kind + ".build_dir")
            build_system = self.cfg.project.build_system
            root = self.root
            project_file = root / self.cfg.project.project_file
            steps = self._build_test_targets(
                kind, build_dir, root, project_file, build_system,
                flags, ldflags, compiler, extra=[])
            return TestBuildResult(
                build_dir, "main", build_system, project_file,
                steps, compiler)

        build_base = test_project.build_dir
        self._require_build_dir(build_base, "test_project.build_dir")
        build_dir = build_base / kind
        root = test_project.source_dir
        project_file = test_project.project_file
        if project_file is None:
            raise BuildError(
                "test_project.project_file is required: set the test project "
                "entry file")
        steps = self._build_test_targets(
            kind, build_dir, root, project_file, test_project.build_system,
            flags, ldflags, compiler,
            extra=list(test_project.configure_args))
        return TestBuildResult(
            build_dir, "test_project", test_project.build_system,
            project_file, steps, compiler)

    def _build_test_targets(self, kind: str, build_dir: Path, root: Path,
                            project_file: Path, build_system: str,
                            flags: list[str], ldflags: list[str],
                            compiler: str,
                            extra: list[str]) -> list[BuildStep]:
        """配置并构建一个测试变体，返回成功执行过的命令记录。

        Args:
            kind (str): ``asan`` 或 ``ubsan``，只用于日志标签。
            build_dir (Path): 构建目录。
            root (Path): 工程源码根目录。
            project_file (Path): 构建入口文件。
            build_system (str): ``cmake`` 或 ``qmake``。
            flags (list[str]): C++ 编译参数。
            ldflags (list[str]): 链接参数。
            compiler (str): C++ 编译器。
            extra (list[str]): configure 阶段追加参数。

        Returns:
            list[BuildStep]: configure 与 build 阶段的命令记录。

        Raises:
            BuildError: 构建系统不受支持或任一阶段失败。
        """
        steps: list[BuildStep] = []
        if build_system == "cmake":
            configure = BuildStep(
                "cmake 配置（{0} 测试）".format(kind), root,
                self._cmake_configure(
                    build_dir, flags, ldflags, extra=extra,
                    compiler=compiler, root=root))
            steps.append(configure)
            self._require_step_ok(configure)
            build = BuildStep(
                "构建（{0} 测试）".format(kind), root,
                self._cmake_build(build_dir, target="", root=root))
            steps.append(build)
            self._require_step_ok(build)
            return steps
        if build_system == "qmake":
            configure = BuildStep(
                "qmake 配置（{0} 测试）".format(kind), build_dir,
                self._qmake_configure(
                    build_dir, flags, ldflags,
                    extra=["CONFIG+=debug"] + list(extra),
                    compiler=compiler, target="", root=root,
                    project_file=project_file))
            steps.append(configure)
            self._require_step_ok(configure)
            build = BuildStep(
                "构建（{0} 测试）".format(kind), build_dir,
                self._qmake_build(build_dir))
            steps.append(build)
            self._require_step_ok(build)
            return steps
        raise BuildError(
            "不支持的 build_system：{0}".format(build_system))

    def run_build(self, kind: str) -> Path:
        """构建指定类型并返回目标路径。

        构建 target 固定取 ``project.target``：配置预检要求构建型检查必须
        配置它，调用方没有第二个来源。

        Args:
            kind (str): ``asan``、``ubsan`` 或 ``debug``。

        Returns:
            Path: 可执行文件路径。

        Raises:
            BuildError: 配置、构建、产物查找或输出复制失败。
        """
        if kind == "asan":
            spec = self.cfg.asan
            section = "asan"
            flags, ldflags, build_dir = (
                spec.cxxflags, spec.ldflags, spec.build_dir)
        elif kind == "ubsan":
            spec = self.cfg.ubsan
            section = "ubsan"
            sanitizer = _ubsan_sanitizer_flags(spec.checks)
            flags = list(spec.cxxflags) + sanitizer
            ldflags = list(spec.ldflags) + sanitizer
            build_dir = spec.build_dir
        elif kind == "debug":
            spec = self.cfg.debug
            section = "debug"
            flags, ldflags, build_dir = spec.cxxflags, [], spec.build_dir
        else:
            raise BuildError(f"未知的构建类型：{kind}")

        target_name = self.cfg.project.target
        _require_compatible_sanitizer_flags(
            spec.compiler, section, list(flags), list(ldflags),
            tuple(spec.checks) if section == "ubsan" else ())
        self._require_build_dir(build_dir, section + ".build_dir")
        if self.cfg.project.build_system == "cmake":
            result = self._cmake_configure(build_dir, flags, ldflags, compiler=spec.compiler)
            if not result.ok:
                raise BuildError(f"cmake 配置（{kind}）失败：\n" + result.output)
            result = self._cmake_build(build_dir, target_name)
        elif self.cfg.project.build_system == "qmake":
            result = self._qmake_configure(build_dir, flags, ldflags, extra=["CONFIG+=debug"],
                                           compiler=spec.compiler, target=target_name)
            if not result.ok:
                raise BuildError(f"qmake 配置（{kind}）失败：\n" + result.output)
            result = self._qmake_build(build_dir)
        else:
            raise BuildError(f"不支持的 build_system：{self.cfg.project.build_system}")
        if not result.ok:
            raise BuildError(f"构建（{kind}）失败：\n" + result.output)

        found = find_executable(build_dir, target_name)
        if found is None:
            raise BuildError(
                f"构建成功，但在 {build_dir} 下找不到可执行文件 "
                f"'{target_name}'；请把 project.target 设为实际产物名")

        out = spec.output
        if out is None:
            return found
        if out.is_dir():
            raise BuildError(f"配置的 output 是目录，需要可执行文件路径：{out}")
        # 运行期二次防御：绕过预检直接调用 Builder（例如库调用/测试）时，
        # output 也不能越出项目根或覆盖已有源码/配置文件。预检与这里共用
        # 同一份校验，两处口径不会相反。
        try:
            check_artifact_file(self.root, out, section + ".output")
        except ConfigError as exc:
            raise BuildError(str(exc))
        if out.resolve() == found.resolve():
            return out
        try:
            ensure_dir(out.parent)
            shutil.copy2(found, out)
            os.chmod(out, out.stat().st_mode | EXECUTABLE_BITS)
        except OSError as exc:
            raise BuildError(f"无法把构建产物复制到 {out}：{exc}")
        return out
