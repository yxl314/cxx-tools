# -*- coding: utf-8 -*-
"""CMake/qmake 构建适配、ASan/UBSan/Debug 构建和产物输出。"""

from __future__ import annotations

from pathlib import Path
import os
import shutil
from shutil import which

from .config.model import Config
from .config.model import LifecycleConfig
from .config.validate import check_build_dir
from .errors import BuildError
from ..common.compile_db import (DatabaseGenerator, GenerationOutcome,
                                 GeneratorFailure, StepOutcome, bear_command,
                                 check_staleness, cmake_configure_command,
                                 compiledb_dry_run_command,
                                 describe_db_problems, format_staleness,
                                 generate_native_database,
                                 qmake_configure_command,
                                 run_database_generators, validate_database)
from ..common.errors import ConfigError
from ..common.pathmatch import ExcludeMatcher
from ..common.paths import EXECUTABLE_BITS, ensure_dir, find_executable
from ..common.process import CommandResult, run_command
from .sources import iter_sources
from .toolchain import make_executable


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


def _ubsan_sanitizer_flags(checks: list[str]) -> list[str]:
    """把 UBSan 检查组拼成编译/链接开关。

    UBSan 的检查组是编译期 ``-fsanitize=`` 参数，不是运行期开关；编译和链接
    必须使用同一组值，否则可能出现"编译插桩但链接缺运行期"或反向不一致。
    因此这里只保留一份拼装逻辑，由 :meth:`Builder._run_build` 同时用于
    cxxflags 与 ldflags。

    Args:
        checks (list[str]): 已校验的 UBSan 组名。

    Returns:
        list[str]: 形如 ``["-fsanitize=undefined,integer"]``；空列表返回空。
    """
    if not checks:
        return []
    return ["-fsanitize=" + ",".join(checks)]


def target_names(cfg: Config, spec: LifecycleConfig) -> list[str]:
    """返回要构建（运行）的 target 列表；targets 优先于 project.target。

    Args:
        cfg (Config): 完整配置对象。
        spec (LifecycleConfig): ASan 或 Valgrind 的配置段。

    Returns:
        list[str]: 要构建并运行的 target 名列表。

    Raises:
        BuildError: 既没有配置 targets，也没有 project.target。
    """
    targets = list(spec.targets)
    if not targets and cfg.project.target:
        targets = [cfg.project.target]
    if not targets:
        raise BuildError("没有配置 target；请设置 project.target 或 targets")
    return targets


def _absolute(root: Path, path: Path) -> Path:
    """把配置里的路径按项目根解析成绝对路径。

    Args:
        root (Path): 项目根目录。
        path (Path): 配置路径（可能是相对路径）。

    Returns:
        Path: 绝对路径（不解析符号链接）。
    """
    return path if path.is_absolute() else (root / path)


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

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        tuple[Path, ...]: 绝对目录路径。
    """
    root = cfg.project.root
    dirs = [_absolute(root, path) for path in (
        cfg.project.build_dir, cfg.asan.build_dir, cfg.ubsan.build_dir,
        cfg.valgrind.build_dir)]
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
        # 并行度只有 [tidy].jobs 一个配置入口（命令行 --jobs 也覆盖它），
        # 构建与 clang-tidy 共用：再加一个 [run].jobs 会让"到底谁生效"变模糊。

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

    def _cmake_configure(self, build_dir: Path, flags: list[str], ldflags: list[str],
                         extra: list[str] | None = None, export_commands: bool = False,
                         compiler: str = "") -> CommandResult:
        """生成 CMake 构建目录；命令构造与编译数据库生成共用。

        Args:
            build_dir (Path): 构建目录。
            flags (list[str]): C++ 编译参数。
            ldflags (list[str]): 链接参数。
            extra (list[str] | None): 额外 cmake 参数。
            export_commands (bool): 是否导出 compile_commands.json。
            compiler (str): C++ 编译器路径。

        Returns:
            CommandResult: cmake configure 结果。
        """
        ensure_dir(build_dir)
        command = cmake_configure_command(
            "cmake", self.root, build_dir, extra=extra or (),
            export_commands=export_commands, build_type="Debug",
            compiler=compiler, flags=flags, ldflags=ldflags)
        return run_command(command, cwd=self.root)

    def _cmake_build(self, build_dir: Path, target: str = "") -> CommandResult:
        """执行 CMake 构建。"""
        cmd = ["cmake", "--build", str(build_dir), "-j", str(self.cfg.tidy.jobs)]
        target = target or self.cfg.project.target
        if target:
            cmd.extend(["--target", target])
        return run_command(cmd, cwd=self.root)

    def _qmake_configure(self, build_dir: Path, flags: list[str], ldflags: list[str],
                         extra: list[str] | None = None, compiler: str = "",
                         target: str = "") -> CommandResult:
        """生成 qmake Makefile。

        Args:
            build_dir (Path): 构建目录。
            flags (list[str]): C++ 编译参数。
            ldflags (list[str]): 链接参数。
            extra (list[str] | None): 额外 qmake 参数。
            compiler (str): C++ 编译器，同时推导对应的 C 编译器。
            target (str): 构建产物名；空表示沿用 .pro 的 TARGET。

        Returns:
            CommandResult: qmake configure 结果。
        """
        ensure_dir(build_dir)
        project = (self.root / self.cfg.project.project_file).resolve()
        if not project.is_file():
            raise BuildError(f"未找到 qmake 工程文件：{project}")
        arguments: list[str] = []
        if compiler:
            arguments.append("QMAKE_CXX=" + compiler)
            arguments.append("QMAKE_CC=" + _cc_from_cxx(compiler))
        if flags:
            arguments.append("QMAKE_CXXFLAGS+=" + " ".join(flags))
        if ldflags:
            arguments.append("QMAKE_LFLAGS+=" + " ".join(ldflags))
        target = target or self.cfg.project.target
        if target:
            # 产物名由 TARGET 决定；QMAKE_TARGET 只是 qmake 生成 Makefile 时的
            # 派生变量，命令行赋给它不会改可执行文件名。
            arguments.append("TARGET=" + target)
        if extra:
            arguments.extend(extra)
        return run_command(
            qmake_configure_command(
                self.cfg.project.qmake, project, arguments=arguments),
            cwd=build_dir)

    def _qmake_build(self, build_dir: Path) -> CommandResult:
        """执行 qmake 项目的 make。"""
        return run_command(
            [make_executable(self.cfg), f"-j{self.cfg.tidy.jobs}"],
            cwd=build_dir)

    def _generate_with_compiledb(self, build_dir: Path,
                                 compiledb: str) -> bool:
        """用 compiledb 生成 compile_commands.json（新旧 CLI + 日志回退）。

        compiledb 0.9 及更早支持 ``compiledb -n <make>`` 干跑；0.10.7 起改成
        只解析构建日志（``compiledb -p <日志>``）。先按旧形式试，失败（或没
        产出文件）时回退到 ``make -n -B`` 落盘日志再让 compiledb 解析，保证
        Windows 上的新版 compiledb 也能生成。

        Args:
            build_dir (Path): 构建目录。
            compiledb (str): compiledb 可执行文件路径。

        Returns:
            bool: 生成成功返回 True。
        """
        make = make_executable(self.cfg)
        path = build_dir / "compile_commands.json"
        result = run_command(
            compiledb_dry_run_command(compiledb, make), cwd=build_dir)
        if result.ok and path.is_file():
            return True
        make_path = which(make) or make
        dry = run_command([make_path, "-n", "-B"], cwd=build_dir)
        if not dry.ok:
            return False
        log_path = build_dir / "compiledb-build.log"
        try:
            log_path.write_text(dry.stdout, encoding="utf-8")
        except OSError:
            return False
        result = run_command(
            [compiledb, "-p", str(log_path), "-o", "compile_commands.json",
             "-f"],
            cwd=build_dir)
        return result.ok and path.is_file()

    def _native_generator(self, build_dir: Path) -> DatabaseGenerator:
        """构造内置 ``make -n -B`` 解析器回退步骤。

        外部工具（尤其 compiledb）在非 ASCII 路径上会按非 UTF-8 解码，写出
        乱码数据库；这里直接把 make 干跑日志按 UTF-8 文本解析，不经过外部
        解码器。失败原因由 :meth:`_note_generation_failure` 翻译成提示。
        """
        make = which(make_executable(self.cfg)) or make_executable(self.cfg)

        def attempt() -> StepOutcome:
            """执行 make 干跑、解析并写盘。"""
            generated = generate_native_database(
                make, build_dir, run_command, root=self.root)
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
            build_dir, run_command, validate=validate_database,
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
        # 有 bear 时优先真实构建记录（与原行为一致）；失败再尝试 compiledb
        # （它可以用 make -n 干跑，不产生构建产物）。两者产出的数据库都要过
        # 健全性校验，坏数据库不能交给 clang-tidy。
        generators = []
        if bear is not None:
            make = which(make_executable(self.cfg)) or make_executable(self.cfg)
            generators.append(DatabaseGenerator(
                name="bear",
                command=tuple(bear_command(
                    bear, make,
                    make_arguments=["-B", "-j{0}".format(self.cfg.tidy.jobs)])),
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
            generators, build_dir, run_command, validate=validate_database,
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
        problems = validate_database(existing)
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
                raise BuildError(describe_db_problems(explicit, problems))
            self._note_staleness(explicit, regenerated=False)
            return explicit

        build_dir = self.cfg.project.build_dir
        self._require_build_dir(build_dir, "project.build_dir")
        reused = self._select_existing_compile_db(
            build_dir / "compile_commands.json")
        if reused is not None:
            return reused
        if self.cfg.project.build_system == "cmake":
            return self._ensure_cmake_compile_db(build_dir)
        if self.cfg.project.build_system == "qmake":
            return self._ensure_qmake_compile_db(build_dir)
        raise BuildError(f"不支持的 build_system：{self.cfg.project.build_system}")

    def _run_build(self, kind: str, target: str = "") -> Path:
        """构建指定类型并返回目标路径。

        Args:
            kind (str): ``asan``、``ubsan`` 或 ``debug``。
            target (str): 可选的构建 target；为空时使用 project.target。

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
            spec = self.cfg.valgrind
            section = "valgrind"
            flags, ldflags, build_dir = spec.cxxflags, [], spec.build_dir
        else:
            raise BuildError(f"未知的构建类型：{kind}")

        target_name = target or self.cfg.project.target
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
        if out.resolve() == found.resolve():
            return out
        try:
            ensure_dir(out.parent)
            shutil.copy2(found, out)
            os.chmod(out, out.stat().st_mode | EXECUTABLE_BITS)
        except OSError as exc:
            raise BuildError(f"无法把构建产物复制到 {out}：{exc}")
        return out

    def build_asan(self, target: str = "") -> Path:
        """构建 ASan Debug 版本并返回可执行文件路径。

        Args:
            target (str): 可选的构建 target；为空时使用 project.target。

        Returns:
            Path: 构建产物路径。

        Raises:
            BuildError: 构建失败或产物不存在。
        """
        return self._run_build("asan", target)

    def build_ubsan(self, target: str = "") -> Path:
        """构建 UBSan 版本并返回可执行文件路径。

        Args:
            target (str): 可选的构建 target；为空时使用 project.target。

        Returns:
            Path: 构建产物路径。

        Raises:
            BuildError: 构建失败或产物不存在。
        """
        return self._run_build("ubsan", target)

    def build_debug(self, target: str = "") -> Path:
        """构建 Valgrind 使用的 Debug 版本并返回路径。

        Args:
            target (str): 可选的构建 target；为空时使用 project.target。

        Returns:
            Path: 构建产物路径。

        Raises:
            BuildError: 构建失败或产物不存在。
        """
        return self._run_build("debug", target)
