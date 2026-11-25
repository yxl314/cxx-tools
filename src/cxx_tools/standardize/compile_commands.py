# -*- coding: utf-8 -*-
"""生成/校验 compile_commands.json：cmake、qmake、原生解析、bear/compiledb。

本模块只保留 standardize 特有的编排：用哪个生成器、何时回退、提示怎么打印；
条目解析/校验、乱码检测、``make -n`` 解析、clang-tidy 数据库清洗、数据库
写入/查找、新鲜度判断都直接调用 :mod:`cxx_tools.common.compile_db`。
"""

import os
import shutil

from cxx_tools.common.compile_db import (CMAKE_EXPORT_ARGUMENT, DB_FILENAME,
                                         DatabaseGenerator, GeneratorFailure,
                                         StepOutcome, bear_command,
                                         clean_database_entries,
                                         cmake_configure_command,
                                         compiledb_dry_run_command,
                                         database_path, entry_arguments,
                                         find_database, find_stale_input,
                                         generate_native_database,
                                         inspect_database, load_entries,
                                         make_tool_name, qmake_configure_command,
                                         run_database_generators,
                                         write_database)
from cxx_tools.common.process import CommandResult

from ..common import host
from .errors import StandardizeError
from .tool_run import run_tool


def _run_as_command_result(command, cwd=None):
    """用 standardize 的 run_tool 执行命令，适配成公共层的 CommandResult。

    Args:
        command (list): 命令与参数。
        cwd (str | None): 工作目录。

    Returns:
        CommandResult: 运行结果（耗时字段对调用方无意义，填 0）。
    """
    code, stdout, stderr = run_tool(command, cwd)
    return CommandResult(list(command), code, stdout, stderr, 0.0)


def prepare_tidy_compile_commands(compile_dir):
    """返回 clang-tidy 可直接使用的编译数据库目录。

    clang-tidy 基于 clang，不认 GCC 专有参数和 qmake ``precompile_header``
    生成的 ``-include <TARGET>``（gcc ``.gch`` 目录）。这类内容会让整份编译
    命令以 clang-diagnostic-error 失败。这里在**两个平台**上都尝试清洗：需要
    清洗时在 ``clang-tidy-db/`` 生成一份副本给 clang-tidy 用，原始
    ``compile_commands.json`` 保持不动；没有需要清洗的参数时直接返回原目录，
    不产生副作用。

    Args:
        compile_dir (str | None): 原始 compile_commands.json 所在目录。

    Returns:
        str | None: 供 clang-tidy 使用的目录；无需处理时原样返回。
    """
    if compile_dir is None:
        return compile_dir
    source = database_path(compile_dir)
    if not source.is_file():
        return compile_dir
    entries = load_entries(source)
    if entries is None:
        return compile_dir
    prepared, changed, _compilers = clean_database_entries(
        entries, source)
    if not changed:
        return compile_dir

    target_dir = os.path.join(compile_dir, "clang-tidy-db")
    target = os.path.join(target_dir, DB_FILENAME)
    try:
        write_database(target, prepared)
    except OSError as exc:
        print("[cxx-standardize] cannot write {0}: {1}".format(target, exc))
        return compile_dir
    return target_dir


def _generate_native(cfg):
    """用内置解析器把 ``make -n -B`` 输出转成 compile_commands.json。

    不经过外部工具：外部工具可能按非 UTF-8 解码 make 输出，工作区路径含
    中文时会生成 mojibake 数据库。这里由 run_tool 按 UTF-8 优先解码，再
    自行解析生成数据库。需要构建目录里已有 Makefile；没有时先用 qmake
    配置一次。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成的 compile_commands.json 所在目录；失败时 None。
    """
    if not _ensure_build_dir(cfg):
        return None
    makefile = os.path.join(cfg["build_dir"], "Makefile")
    if not os.path.isfile(makefile):
        if cfg.get("build_system") == "cmake":
            # 显式声明为 CMake 的测试工程没有 Makefile（Ninja 等生成器）时
            # 不能把 CMakeLists.txt 当成 qmake 工程文件。
            return None
        project_file = _find_pro_file(cfg)
        if not project_file:
            print("[cxx-standardize] native parser: no Makefile in {0} and "
                  "no qmake project found".format(cfg["build_dir"]))
            return None
        qmake = shutil.which(cfg["qmake"])
        if qmake is None:
            print("[cxx-standardize] qmake not found: {0}".format(cfg["qmake"]))
            return None
        print("[cxx-standardize] generating compile_commands.json with qmake "
              "(native parser)")
        command = qmake_configure_command(
            qmake, project_file, arguments=cfg.get("qmake_args") or (),
            project_first=False)
        code, _stdout, stderr = run_tool(command, cfg["build_dir"])
        if code != 0:
            print("[cxx-standardize] qmake failed")
            if stderr.strip():
                print(stderr.strip())
            return None
    make_name = make_tool_name(cfg["make"])
    make = shutil.which(make_name)
    if make is None:
        print("[cxx-standardize] native parser: make not found: {0}".format(
            make_name))
        return None
    generated = generate_native_database(
        make, cfg["build_dir"], _run_as_command_result, mode="loose")
    if generated.error == "command":
        print("[cxx-standardize] native parser: {0} -n -B failed".format(
            make_name))
        if generated.result.stderr.strip():
            print(generated.result.stderr.strip())
        return None
    if generated.error == "empty":
        print("[cxx-standardize] native parser: no compile commands found in "
              "the make dry-run output")
        return None
    if generated.error == "write":
        print("[cxx-standardize] cannot write compile_commands.json: {0}"
              .format(generated.detail))
        return None
    print("[cxx-standardize] native parser generated compile_commands.json "
          "with {0} entries".format(len(generated.entries)))
    return cfg["build_dir"]


def find_compile_commands(cfg):
    """查找 compile_commands.json 并返回所在目录。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 文件所在目录；未找到时为 None。
    """
    root = cfg["root"]
    candidates = [
        cfg["build_dir"],
        root,
        os.path.join(root, "build"),
        os.path.join(root, "build", "ci"),
    ]
    return find_database(candidates)


# 编译数据库新鲜度：外部预生成的 compile_commands.json 可能滞后于工程
# 文件 / 源文件。比较对象是 .pro / CMakeLists.txt 与本次发现的源文件；
# 严格"比数据库新"才算陈旧，相等不算，避免文件系统时间精度或生成顺序造成
# 每次都误报。
def _database_input_paths(cfg, sources):
    """返回参与编译数据库新鲜度比对的输入文件。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件列表。

    Returns:
        list[str]: 存在的工程文件（.pro/CMakeLists.txt）与源文件路径。
    """
    paths = []
    project_file = cfg.get("project_file")
    if project_file:
        paths.append(project_file)
    root = cfg.get("root")
    if isinstance(root, str) and root:
        try:
            names = os.listdir(root)
        except OSError:
            names = []
        for name in sorted(names):
            if name.endswith(".pro"):
                paths.append(os.path.join(root, name))
        cmake = os.path.join(root, "CMakeLists.txt")
        if os.path.isfile(cmake):
            paths.append(cmake)
    paths.extend(sources or [])
    return [path for path in paths if os.path.isfile(path)]


def find_stale_database_input(cfg, compile_dir, sources=None):
    """返回比编译数据库更新的输入文件，用于判断数据库是否陈旧。

    只比较工程文件与本次发现的源文件，并且严格大于数据库修改时间才算陈旧；
    mtime 相等（同秒内生成、文件系统精度有限）不判陈旧，避免每次运行都误报。

    Args:
        cfg (dict): 完整配置。
        compile_dir (str): compile_commands.json 所在目录。
        sources (list[str] | None): 本次发现的待处理源文件列表。

    Returns:
        str | None: 比数据库新的最新一个输入文件；数据库不存在或不陈旧时
        为 None。
    """
    stale = find_stale_input(
        database_path(compile_dir), _database_input_paths(cfg, sources))
    if stale is None:
        return None
    return str(stale)


def _database_regeneration_command(cfg):
    """返回重新生成编译数据库的建议命令。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 建议命令；推断不出构建系统时为 None。
    """
    root = cfg.get("root", ".")
    project_file = cfg.get("project_file")
    if project_file:
        return "qmake -after CONFIG-=precompile_header {0} && make -n -B".format(
            project_file)
    if isinstance(root, str):
        try:
            names = sorted(os.listdir(root))
        except OSError:
            names = []
        pro_files = [name for name in names if name.endswith(".pro")]
        if len(pro_files) == 1:
            return ("qmake -after CONFIG-=precompile_header {0} && "
                    "make -n -B".format(os.path.join(root, pro_files[0])))
        if os.path.isfile(os.path.join(root, "CMakeLists.txt")):
            return ("cmake -S {0} -B {1} {2}".format(
                root, cfg.get("build_dir", "build"), CMAKE_EXPORT_ARGUMENT))
    return None


def _warn_stale_database(cfg, compile_dir, newer):
    """打印编译数据库陈旧警告和建议命令。

    Args:
        cfg (dict): 完整配置。
        compile_dir (str): compile_commands.json 所在目录。
        newer (str): 比数据库新的输入文件。
    """
    database = os.path.join(compile_dir, DB_FILENAME)
    print("[cxx-standardize] WARNING: compile database may be stale: "
          "{0} is older than {1}".format(database, newer))
    suggestion = _database_regeneration_command(cfg)
    if suggestion:
        print("[cxx-standardize]   regenerate it with: {0}".format(suggestion))
    else:
        print("[cxx-standardize]   regenerate it with your build system")


def _ensure_build_dir(cfg):
    """创建 build_dir。

    Args:
        cfg (dict): 完整配置。

    Returns:
        bool: 创建成功或目录已存在时返回 True。
    """
    build_dir = cfg["build_dir"]
    if not os.path.isdir(build_dir):
        try:
            os.makedirs(build_dir)
        except OSError as exc:
            print("[cxx-standardize] cannot create build dir: {0}".format(exc))
            return False
    return True


def _report_cmake_failure(failure: GeneratorFailure):
    """输出 cmake configure 失败的提示（stdout/stderr 与原有文案一致）。"""
    if failure.error != "command":
        return
    print("[cxx-standardize] cmake configure failed")
    if failure.result is not None and failure.result.stderr.strip():
        print(failure.result.stderr.strip())


def _generate_cmake(cfg):
    """用 CMake configure 生成 compile_commands.json。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成文件所在目录；未生成时为 None。
    """
    if cfg.get("build_system") == "qmake":
        # 显式声明为 qmake 的测试工程即使源码目录里还有 CMakeLists.txt，
        # 也不能改用 CMake 生成数据库。
        return None
    cmake_file = os.path.join(cfg["root"], "CMakeLists.txt")
    if not os.path.isfile(cmake_file):
        return None
    cmake = shutil.which(cfg["cmake"])
    if cmake is None:
        print("[cxx-standardize] cmake not found")
        return None
    if not _ensure_build_dir(cfg):
        return None
    command = cmake_configure_command(
        cmake, cfg["root"], cfg["build_dir"], export_commands=True,
        extra=cfg.get("cmake_args") or ())
    print("[cxx-standardize] generating compile_commands.json with CMake")
    outcome = run_database_generators(
        [DatabaseGenerator(name="cmake", command=tuple(command),
                           cwd=cfg["root"])],
        cfg["build_dir"], _run_as_command_result,
        on_failure=_report_cmake_failure)
    if outcome.database is None:
        return None
    return cfg["build_dir"]


def _find_pro_file(cfg):
    """查找 qmake 工程文件。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: ``.pro`` 文件路径；找不到时为 None。

    Raises:
        StandardizeError: 项目根目录有多个 ``.pro`` 且未配置
            ``standardize.project_file``。
    """
    if cfg.get("project_file"):
        return cfg["project_file"]
    candidates = sorted(
        item for item in os.listdir(cfg["root"])
        if item.endswith(".pro") and
        os.path.isfile(os.path.join(cfg["root"], item)))
    if len(candidates) == 1:
        return os.path.join(cfg["root"], candidates[0])
    if len(candidates) > 1:
        raise StandardizeError(
            "multiple .pro files; set standardize.project_file: " +
            ", ".join(candidates))
    return None


def _report_qmake_generation_failure(failure: GeneratorFailure):
    """输出 qmake 生成器序列中 compiledb/bear 失败的提示。

    内置原生解析器自己的提示在 :func:`_generate_native` 里打印。
    """
    if failure.generator == "compiledb":
        print("[cxx-standardize] compiledb did not generate "
              "compile_commands.json; using the built-in native parser")
    elif failure.generator == "bear" and failure.error != "unavailable":
        print("[cxx-standardize] bear could not generate compile_commands.json")
        if failure.result is not None and failure.result.stderr.strip():
            print(failure.result.stderr.strip())


def _bear_generator(cfg, bear, make):
    """构造 bear 生成步骤（真实构建一次）；make 不可用时只打印提示。"""
    if make is None:
        def attempt():
            """报告 make 不可用。"""
            print("[cxx-standardize] make not found")
            return StepOutcome(False, error="unavailable")

        return DatabaseGenerator(name="bear", attempt=attempt)
    return DatabaseGenerator(
        name="bear", command=tuple(bear_command(bear, make)),
        cwd=cfg["build_dir"],
        on_attempt=lambda: print(
            "[cxx-standardize] falling back to bear + make (will build the "
            "project)"))


def _generate_qmake(cfg):
    """用 qmake 生成 compile_commands.json。

    先执行 qmake 配置，然后依次尝试：compiledb
    （``-n -f make -c <make>``，不实际编译）→ 内置原生解析器（``make -n -B``，不实际编译）→ bear + make（会真实
    构建一次）。原生解析器按 UTF-8 处理输出，是中文路径的可靠回退。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成文件所在目录；未生成时为 None。
    """
    if cfg.get("build_system") == "cmake":
        # 显式声明为 CMake 的测试工程不能用 qmake 生成数据库。
        return None
    project_file = _find_pro_file(cfg)
    if not project_file:
        return None
    qmake = shutil.which(cfg["qmake"])
    if qmake is None:
        message = "[cxx-standardize] qmake not found: {0}".format(cfg["qmake"])
        if host.is_windows():
            message += (
                "; checked {0} in PATH; set qmake explicitly in the config"
                .format(", ".join(host.WINDOWS_QMAKE_CANDIDATES)))
        print(message)
        return None
    compiledb = shutil.which(cfg["compiledb"])
    bear = shutil.which(cfg["bear"])
    make = shutil.which(make_tool_name(cfg["make"]))
    if compiledb is None and make is None and bear is None:
        print("[cxx-standardize] qmake/make/compiledb/bear not found; cannot "
              "generate compile_commands.json")
        return None
    if not _ensure_build_dir(cfg):
        return None
    print("[cxx-standardize] generating compile_commands.json with qmake")
    # qmake 的参数（如 -after CONFIG-=precompile_header）必须放在工程文件
    # 之前，qmake 按出现顺序解析 -after 之后的变量赋值。
    command = qmake_configure_command(
        qmake, project_file, arguments=cfg.get("qmake_args") or (),
        project_first=False)
    code, _stdout, stderr = run_tool(command, cfg["build_dir"])
    if code != 0:
        print("[cxx-standardize] qmake failed")
        if stderr.strip():
            print(stderr.strip())
        return None

    generators = []
    if compiledb is not None:
        generators.append(DatabaseGenerator(
            name="compiledb",
            command=tuple(compiledb_dry_run_command(
                compiledb, make_tool_name(cfg["make"]))),
            cwd=cfg["build_dir"]))
    generators.append(DatabaseGenerator(
        name="native parser",
        attempt=lambda: StepOutcome(ok=_generate_native(cfg) is not None)))
    if bear is not None:
        generators.append(_bear_generator(cfg, bear, make))
    outcome = run_database_generators(
        generators, cfg["build_dir"], _run_as_command_result,
        on_failure=_report_qmake_generation_failure)
    if outcome.database is None:
        return None
    return cfg["build_dir"]


def generate_compile_commands(cfg):
    """尝试根据项目类型自动生成 compile_commands.json。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 生成文件所在目录；生成失败时为 None。
    """
    generated = _generate_cmake(cfg)
    if generated:
        return generated
    generated = _generate_qmake(cfg)
    if generated:
        return generated
    # 构建目录里已有配置好的 Makefile 时（例如外部脚本先跑过 qmake），
    # 即使从工程文件推断不出构建系统，也可以直接用原生解析器生成数据库。
    makefile = os.path.join(cfg["build_dir"], "Makefile")
    if os.path.isfile(makefile):
        generated = _generate_native(cfg)
        if generated:
            return generated
    if not os.path.isfile(os.path.join(cfg["root"], "CMakeLists.txt")):
        print("[cxx-standardize] cannot detect CMake/qmake project for compile_commands.json")
    return None


def _report_database_problems(report):
    """输出 file / include 目录校验的警告，不阻止继续使用数据库。

    Args:
        report (DatabaseReport): :func:`cxx_tools.common.compile_db.inspect_database`
            的结果。
    """
    if report.missing_file_count:
        print("[cxx-standardize] warning: compile_commands.json has {0} "
              "entries whose file does not exist (e.g. {1})".format(
                  report.missing_file_count,
                  report.missing_files[0]))
    if report.missing_include_dir_count:
        print("[cxx-standardize] warning: compile_commands.json has {0} "
              "missing -I/-isystem directories (e.g. {1})".format(
                  report.missing_include_dir_count,
                  report.missing_include_dirs[0]))


def _print_database_damage_hint(compile_dir):
    """输出"数据库疑似编码损坏，改用原生解析"的明确提示。

    Args:
        compile_dir (str): 损坏数据库所在目录。
    """
    print("[cxx-standardize] compile_commands.json at {0} appears to be "
          "encoding-damaged (latin-1 mojibake in paths/commands); the "
          "database cannot be trusted for tidy".format(compile_dir))
    print("[cxx-standardize] regenerate it with the built-in native parser "
          "(make -n -B output parsed as UTF-8)"
          "（编译数据库疑似编码损坏，请改用原生解析生成）")


def _recover_compile_commands(cfg):
    """数据库不可用时用内置原生解析器重新生成。

    原生解析器优先（避免外部工具的非 UTF-8 解码缺陷）；没有 Makefile
    时对 CMake 项目退回重新 configure。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 重新生成且校验通过的数据库目录；失败时 None。
    """
    if not cfg.get("auto_compile_commands", True):
        print("[cxx-standardize] auto_compile_commands is disabled; cannot "
              "regenerate the damaged database automatically")
        return None
    print("[cxx-standardize] falling back to the built-in native parser "
          "(make -n -B output parsed as UTF-8)")
    generated = _generate_native(cfg)
    if generated is None:
        # CMake/Ninja 工程可能没有 Makefile，退回对应构建系统的 configure。
        # 测试工程走它自己的构建系统生成器（含多配置数据库查找）。
        if cfg.get("build_system") == "cmake":
            generated = _generate_cmake_test_project(cfg)
        elif cfg.get("build_system") == "qmake":
            generated = _generate_qmake(cfg)
        else:
            generated = _generate_cmake(cfg)
    if generated is None:
        print("[cxx-standardize] native fallback failed; delete or fix the "
              "damaged compile_commands.json and regenerate it")
        return None
    report = inspect_database(database_path(generated))
    if not report.readable or report.encoding_damaged:
        print("[cxx-standardize] regenerated compile_commands.json is still "
              "unusable")
        return None
    return generated


def _checked_compile_commands(cfg, directory):
    """校验数据库；编码损坏时尝试原生回退。

    Args:
        cfg (dict): 完整配置。
        directory (str): 数据库所在目录。

    Returns:
        str | None: 可用的数据库目录；不可用且回退失败时为 None。
    """
    report = inspect_database(database_path(directory))
    if report.readable and not report.encoding_damaged:
        _report_database_problems(report)
        return directory
    if report.readable:
        _print_database_damage_hint(directory)
    else:
        print("[cxx-standardize] compile_commands.json is not valid JSON: {0}"
              .format(directory))
    return _recover_compile_commands(cfg)


def _prepare_single_compile_commands(cfg, sources=None):
    """查找或生成 compile_commands.json，校验健全性并检查新鲜度。

    找到或生成数据库后都校验：JSON 可读、条目 ``file`` 存在、
    ``-I``/``-isystem`` 目录存在、路径与命令不含 latin-1 乱码特征。文件/
    include 目录缺失只告警；编码损坏说明数据库不可信（clang-tidy 会表现为
    框架头文件大面积 file not found），此时输出明确提示并回退到内置原生
    解析器重新生成。``auto_compile_commands = false`` 时不擅自生成：损坏
    数据库被拒绝使用并明确报错。

    已有的数据库还要和工程文件/源文件比较 mtime：过期时打印显著 WARNING；
    ``auto_compile_commands = true`` 时自动重新生成，false 时只告警、不改
    数据库文件。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件，用于新鲜度比对。

    Returns:
        str | None: compile_commands.json 所在目录；不可用时为 None。
    """
    found = find_compile_commands(cfg)
    if found:
        stale_input = find_stale_database_input(cfg, found, sources)
        if stale_input is not None:
            _warn_stale_database(cfg, found, stale_input)
            if cfg["auto_compile_commands"]:
                print("[cxx-standardize] auto_compile_commands is enabled; "
                      "regenerating the compile database")
                generated = generate_compile_commands(cfg)
                if generated:
                    checked = _checked_compile_commands(cfg, generated)
                    if checked:
                        print("[cxx-standardize] compile_commands: {0}"
                              .format(checked))
                        return checked
                print("[cxx-standardize] could not regenerate the compile "
                      "database; using the existing one")
        checked = _checked_compile_commands(cfg, found)
        if checked:
            print("[cxx-standardize] compile_commands: {0}".format(checked))
            return checked
        print("[cxx-standardize] compile_commands.json unusable; continuing "
              "without it")
        return None
    if not cfg["auto_compile_commands"]:
        print("[cxx-standardize] compile_commands.json not found; continuing "
              "without it")
        return None
    generated = generate_compile_commands(cfg)
    if not generated:
        print("[cxx-standardize] continuing without compile_commands.json")
        return None
    checked = _checked_compile_commands(cfg, generated)
    if checked:
        print("[cxx-standardize] compile_commands: {0}".format(checked))
        return checked
    print("[cxx-standardize] generated compile_commands.json is unusable; "
          "continuing without it")
    return None


# CMake 多配置生成器（Visual Studio、Xcode、Ninja Multi-Config 等）可能把
# compile_commands.json 写进配置子目录；这些是 CMake 的标准配置名。
_CMAKE_MULTI_CONFIG_NAMES = ("Debug", "Release", "RelWithDebInfo", "MinSizeRel")


def _test_project_config(cfg):
    """返回测试工程的编译数据库生成配置。

    测试工程复用主工程的大部分工具配置，但源码根、构建目录、构建系统和
    configure/build 参数来自 ``[test_project]``。``root`` 取入口文件所在
    目录：CMake 的 ``-S`` 与 qmake 的工程文件查找都以它为准。

    Args:
        cfg (dict): 完整配置。

    Returns:
        dict | None: 测试工程配置视图；未配置测试工程时为 None。
    """
    test = cfg.get("test_project")
    if not test:
        return None
    child = dict(cfg)
    child["root"] = os.path.dirname(test["project_file"])
    child["build_dir"] = test["build_dir"]
    child["project_file"] = test["project_file"]
    child["build_system"] = test["build_system"]
    child["build"] = test["build"]
    child["build_args"] = list(test["build_args"])
    child["clean_paths"] = list(test["clean_paths"])
    if test["build_system"] == "cmake":
        child["cmake_args"] = list(test["configure_args"])
        child["qmake_args"] = []
    else:
        # qmake_args 是历史字段，排在通用 configure_args 之前，保持旧配置
        # 里 "-after CONFIG-=precompile_header" 之类的顺序语义。
        child["cmake_args"] = []
        child["qmake_args"] = (
            list(test["qmake_args"]) + list(test["configure_args"]))
    child["auto_compile_commands"] = True
    child.pop("test_project", None)
    return child


def _test_project_database_candidates(child):
    """返回测试工程编译数据库的候选目录（按优先级）。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        list[str]: 构建目录本身与多配置生成器的标准配置子目录。
    """
    build_dir = child["build_dir"]
    candidates = [build_dir]
    candidates.extend(
        os.path.join(build_dir, name) for name in _CMAKE_MULTI_CONFIG_NAMES)
    return candidates


def _find_test_project_database(child):
    """查找测试工程已有的编译数据库目录。

    先查构建目录与标准配置子目录；再兜底扫描构建目录的一级子目录，兼容
    自定义配置名的多配置生成器。返回顺序稳定，避免误取主工程数据库。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        str | None: 数据库所在目录；不存在时为 None。
    """
    found = find_database(_test_project_database_candidates(child))
    if found is not None:
        return found
    build_dir = child["build_dir"]
    try:
        names = sorted(os.listdir(build_dir))
    except OSError:
        return None
    nested = [os.path.join(build_dir, name) for name in names
              if os.path.isdir(os.path.join(build_dir, name))]
    return find_database(nested)


def _discard_test_project_database(child):
    """删除测试工程旧的编译数据库，避免 configure 失败时误用旧库。

    只删除候选目录（含兜底扫描到的多配置子目录）下的
    ``compile_commands.json``，不动其他构建产物。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        bool: 全部删除成功（或本来就不存在）时返回 True。
    """
    directories = list(_test_project_database_candidates(child))
    found = _find_test_project_database(child)
    if found is not None and found not in directories:
        directories.append(found)
    for directory in directories:
        path = database_path(directory)
        if not path.is_file():
            continue
        try:
            path.unlink()
        except OSError as exc:
            print("[cxx-standardize] cannot remove stale test_project "
                  "compile_commands.json {0}: {1}".format(path, exc))
            return False
    return True


def _invalid_test_project_database_entries(entries):
    """返回缺少 ``file`` 或 ``command``/``arguments`` 的条目序号。

    Args:
        entries (list): ``load_entries`` 读出的原始条目。

    Returns:
        list[int]: 1 基的非法条目序号。
    """
    invalid = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            invalid.append(index)
            continue
        file_path = entry.get("file")
        if not isinstance(file_path, str) or not file_path.strip():
            invalid.append(index)
            continue
        if entry_arguments(entry) is None:
            invalid.append(index)
    return invalid


def _generate_cmake_test_project(child):
    """用 CMake 为测试工程生成独立编译数据库。

    执行 ``cmake -S <入口目录> -B <build_dir> -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
    <configure_args>``，然后校验生成的 JSON/条目。生成前先删除旧数据库：
    configure 失败或生成器不导出数据库时宁可明确报错，也不静默沿用旧库。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        str | None: 校验通过的数据库目录；失败时为 None。
    """
    cmake = shutil.which(child["cmake"])
    if cmake is None:
        print("[cxx-standardize] test_project: cmake not found: {0}".format(
            child["cmake"]))
        return None
    if not _ensure_build_dir(child):
        return None
    if not _discard_test_project_database(child):
        return None
    command = cmake_configure_command(
        cmake, child["root"], child["build_dir"], export_commands=True,
        extra=child.get("cmake_args") or ())
    print("[cxx-standardize] generating test_project compile_commands.json "
          "with CMake")
    code, _stdout, stderr = run_tool(command, child["build_dir"])
    if code != 0:
        print("[cxx-standardize] test_project cmake configure failed")
        if stderr.strip():
            print(stderr.strip())
        return None
    directory = _find_test_project_database(child)
    if directory is None:
        print("[cxx-standardize] test_project cmake configure did not produce "
              "compile_commands.json under {0}".format(child["build_dir"]))
        print("[cxx-standardize] CMAKE_EXPORT_COMPILE_COMMANDS requires a "
              "single-config Makefile/Ninja generator; the Visual Studio "
              "generator does not support it. Use a supported generator or "
              "export the database with build_args (e.g. [\"--config\", "
              "\"Debug\"]) for multi-config generators")
        return None
    entries = load_entries(database_path(directory))
    if entries is None:
        print("[cxx-standardize] test_project compile_commands.json is not "
              "valid JSON: {0}".format(directory))
        return None
    if not entries:
        print("[cxx-standardize] test_project compile_commands.json is empty "
              "(no compile commands): {0}".format(directory))
        return None
    report = inspect_database(database_path(directory))
    if report.encoding_damaged:
        print("[cxx-standardize] test_project compile_commands.json appears "
              "to be encoding-damaged: {0}".format(directory))
        return None
    invalid = _invalid_test_project_database_entries(entries)
    if invalid:
        print("[cxx-standardize] test_project compile_commands.json has "
              "invalid entries (missing file or command/arguments): {0} "
              "(e.g. entry {1})".format(directory, invalid[0]))
        return None
    return directory


def _generate_test_project_compile_commands(child):
    """按测试工程声明的构建系统生成编译数据库。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        str | None: 数据库目录；失败时为 None。
    """
    if child["build_system"] == "cmake":
        return _generate_cmake_test_project(child)
    return _generate_qmake(child)


def _build_cmake_test_project(child):
    """用 ``cmake --build <build_dir>`` 构建测试工程。

    并行度交给 cmake 的 ``--parallel``；``build_args`` 原样追加在
    ``cmake --build`` 之后，因此可以直接写多配置生成器的
    ``["--config", "Debug"]``。需要传给底层构建工具的参数由配置自己加
    ``--`` 前缀（cmake 会把 ``--`` 之后的参数透传）。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        bool: 构建成功时返回 True。
    """
    cmake = shutil.which(child["cmake"])
    if cmake is None:
        print("[cxx-standardize] test_project: cmake not found: {0}".format(
            child["cmake"]))
        return False
    command = [cmake, "--build", child["build_dir"]]
    jobs = child.get("jobs") or 0
    if jobs > 0:
        command.extend(["--parallel", str(jobs)])
    command.extend(child.get("build_args") or [])
    print("[cxx-standardize] building test_project for generated headers")
    code, _stdout, stderr = run_tool(command, child["build_dir"])
    if code != 0:
        print("[cxx-standardize] test_project build failed")
        if stderr.strip():
            print(stderr.strip())
        return False
    return True


def _build_test_project(child):
    """构建测试工程，生成 moc/rcc 等 clang-tidy 解析所需文件。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        bool: 构建成功或无需构建时为 True。
    """
    if not child.get("build", True):
        return True
    if child["build_system"] == "cmake":
        return _build_cmake_test_project(child)
    make_name = make_tool_name(child["make"])
    make = shutil.which(make_name)
    if make is None:
        print("[cxx-standardize] test_project: make not found: {0}".format(
            make_name))
        return False
    command = [make] + list(child.get("build_args") or [])
    print("[cxx-standardize] building test_project for generated headers")
    code, _stdout, stderr = run_tool(command, child["build_dir"])
    if code != 0:
        print("[cxx-standardize] test_project build failed")
        if stderr.strip():
            print(stderr.strip())
        return False
    return True


def _prepare_test_project_compile_commands(cfg):
    """生成或复用测试工程的编译数据库。

    已有的数据库先校验；没有或不可用时按 ``build_system`` 重新生成。复用
    多配置生成器写在配置子目录里的数据库时，返回的实际目录会被合并阶段
    使用。生成或构建失败都会明确报错并返回 None——调用方不会拿主工程数据库
    顶替测试工程数据库。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 测试工程数据库目录；未配置或生成失败时为 None。
    """
    child = _test_project_config(cfg)
    if child is None:
        return None
    found = _find_test_project_database(child)
    if found is not None:
        report = inspect_database(database_path(found))
        if report.readable and not report.encoding_damaged:
            checked = _checked_compile_commands(child, found)
            if checked:
                if not _build_test_project(child):
                    return None
                print("[cxx-standardize] test compile_commands: {0}".format(
                    checked))
                return checked
        else:
            print("[cxx-standardize] test_project compile_commands.json is "
                  "unusable; regenerating: {0}".format(found))
    generated = _generate_test_project_compile_commands(child)
    if not generated:
        print("[cxx-standardize] WARNING: test_project compile database is "
              "unavailable; continuing without it")
        return None
    checked = _checked_compile_commands(child, generated)
    if checked:
        if not _build_test_project(child):
            return None
        print("[cxx-standardize] test compile_commands: {0}".format(checked))
        return checked
    print("[cxx-standardize] test_project compile database is unusable")
    return None


def _merge_compile_commands(cfg, main_dir, test_dir):
    """把主工程与测试工程的编译数据库合并到独立目录。

    两个数据库的 ``directory`` 字段保持原值，clang-tidy 按条目自己的
    工作目录解析命令；合并只负责让同一个 ``-p`` 能查到两类文件。

    Args:
        cfg (dict): 完整配置。
        main_dir (str | None): 主工程数据库目录。
        test_dir (str): 测试工程数据库目录。

    Returns:
        str | None: 合并后的数据库目录；读取失败时为 None。
    """
    merged = []
    seen = set()
    for directory in (main_dir, test_dir):
        if directory is None:
            continue
        entries = load_entries(database_path(directory))
        if entries is None:
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            file_path = entry.get("file")
            if not isinstance(file_path, str):
                continue
            key = os.path.normcase(os.path.abspath(file_path))
            if key in seen:
                continue
            seen.add(key)
            merged.append(entry)
    if not merged:
        return None
    target_dir = os.path.join(cfg["build_dir"], "compile-db")
    try:
        write_database(database_path(target_dir), merged)
    except OSError as exc:
        print("[cxx-standardize] cannot write merged compile database: {0}"
              .format(exc))
        return None
    return target_dir


def prepare_compile_commands(cfg, sources=None):
    """准备主工程与可选测试工程的编译数据库。

    没有 ``[test_project]`` 时与单工程行为完全一致；配置后分别生成/校验
    两个数据库，再合并到一个目录供 clang-tidy 使用。测试工程不能复用主
    工程的 release 编译参数，否则 debug/testlib 等差异会让测试文件失败。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件。

    Returns:
        str | None: 编译数据库所在目录；都不可用时为 None。
    """
    main_dir = _prepare_single_compile_commands(cfg, sources)
    test_dir = _prepare_test_project_compile_commands(cfg)
    if test_dir is None:
        return main_dir
    if main_dir is None:
        return test_dir
    merged = _merge_compile_commands(cfg, main_dir, test_dir)
    if merged:
        print("[cxx-standardize] merged compile_commands: {0}".format(merged))
        return merged
    return main_dir
