# -*- coding: utf-8 -*-
"""编译数据库生成器编排：cmake、qmake、原生解析、bear/compiledb。

职责边界：本模块只负责“产出可用的 compile_commands.json 目录”，包括主工程
的生成器选择与失败提示、测试工程独立数据库的生成与构建、以及主/测试数据库
的合并。数据库的健全性校验、新鲜度判断与损坏恢复不属于本模块，见
:mod:`cxx_tools.standardize.compile_db.validate` 与
:mod:`cxx_tools.standardize.compile_db.recover`；本模块不反向依赖它们。
"""

import os
import shutil

from cxx_tools.common import host
from cxx_tools.common.paths import path_key
from cxx_tools.common.compile_db.database import (database_path,
                                                  find_database,
                                                  inspect_database,
                                                  load_entries,
                                                  write_database)
from cxx_tools.common.compile_db.entries import (entry_arguments,
                                                  entry_directory)
from cxx_tools.common.compile_db.generate import (DatabaseGenerator,
                                                  GeneratorFailure,
                                                  StepOutcome, bear_command,
                                                  cmake_configure_command,
                                                  compiledb_dry_run_command,
                                                  generate_native_database,
                                                  make_tool_name,
                                                  qmake_configure_command,
                                                  run_database_generators)
from cxx_tools.common.process import run_command
from cxx_tools.common.test_project import pro_files

from ..errors import StandardizeError



def _print_stderr(result):
    """打印命令结果里的 stderr（有内容时）。

    生成器失败提示都要带上子进程的 stderr；六处各写一遍 ``if ...strip()``
    既啰嗦又容易漏掉空行判断，统一走这一份。

    Args:
        result (CommandResult | None): 命令执行结果；None 时什么都不打印。
    """
    if result is not None and result.stderr.strip():
        print(result.stderr.strip())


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


def _run_qmake_config(cfg, qmake, project_file):
    """执行一次 qmake configure；失败时打印统一提示。

    qmake 的参数（如 ``-after CONFIG-=precompile_header``）必须放在工程文件
    之前，qmake 按出现顺序解析 ``-after`` 之后的变量赋值。原生解析器与 qmake
    生成器都要先配置一次，命令构造与失败提示因此共用这一份。

    Args:
        cfg (dict): 完整配置。
        qmake (str): qmake 可执行文件路径。
        project_file (str): ``.pro`` 工程文件路径。

    Returns:
        bool: configure 成功返回 True。
    """
    command = qmake_configure_command(
        qmake, project_file, arguments=cfg.get("qmake_args") or (),
        project_first=False)
    result = run_command(command, cfg["build_dir"])
    if result.returncode == 0:
        return True
    print("[cxx-standardize] qmake failed")
    _print_stderr(result)
    return False


def generate_native(cfg):
    """用内置解析器把 ``make -n -B`` 输出转成 compile_commands.json。

    不经过外部工具：外部工具可能按非 UTF-8 解码 make 输出，工作区路径含
    中文时会生成 mojibake 数据库。这里由公共进程层按 UTF-8 优先解码，再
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
        if not _run_qmake_config(cfg, qmake, project_file):
            return None
    make_name = make_tool_name(cfg["make"])
    make = shutil.which(make_name)
    if make is None:
        print("[cxx-standardize] native parser: make not found: {0}".format(
            make_name))
        return None
    generated = generate_native_database(
        make, cfg["build_dir"], run_command, mode="loose")
    if generated.error == "command":
        print("[cxx-standardize] native parser: {0} -n -B failed".format(
            make_name))
        _print_stderr(generated.result)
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
    candidates = pro_files(cfg["root"])
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise StandardizeError(
            "multiple .pro files; set standardize.project_file: " +
            ", ".join(os.path.basename(item) for item in candidates))
    return None


def _report_cmake_failure(failure: GeneratorFailure):
    """输出 cmake configure 失败的提示。"""
    if failure.error != "command":
        return
    print("[cxx-standardize] cmake configure failed")
    _print_stderr(failure.result)


def generate_cmake(cfg):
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
        cfg["build_dir"], run_command,
        on_failure=_report_cmake_failure)
    if outcome.database is None:
        return None
    return cfg["build_dir"]


def _report_qmake_generation_failure(failure: GeneratorFailure):
    """输出 qmake 生成器序列中 compiledb/bear 失败的提示。

    内置原生解析器自己的提示在 :func:`generate_native` 里打印。
    """
    if failure.generator == "compiledb":
        print("[cxx-standardize] compiledb did not generate "
              "compile_commands.json; using the built-in native parser")
    elif failure.generator == "bear" and failure.error != "unavailable":
        print("[cxx-standardize] bear could not generate compile_commands.json")
        _print_stderr(failure.result)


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


def generate_qmake(cfg):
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
    if not _run_qmake_config(cfg, qmake, project_file):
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
        attempt=lambda: StepOutcome(ok=generate_native(cfg) is not None)))
    if bear is not None:
        generators.append(_bear_generator(cfg, bear, make))
    outcome = run_database_generators(
        generators, cfg["build_dir"], run_command,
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
    generated = generate_cmake(cfg)
    if generated:
        return generated
    generated = generate_qmake(cfg)
    if generated:
        return generated
    # 构建目录里已有配置好的 Makefile 时（例如外部脚本先跑过 qmake），
    # 即使从工程文件推断不出构建系统，也可以直接用原生解析器生成数据库。
    makefile = os.path.join(cfg["build_dir"], "Makefile")
    if os.path.isfile(makefile):
        generated = generate_native(cfg)
        if generated:
            return generated
    if not os.path.isfile(os.path.join(cfg["root"], "CMakeLists.txt")):
        print("[cxx-standardize] cannot detect CMake/qmake project for compile_commands.json")
    return None


# CMake 多配置生成器（Visual Studio、Xcode、Ninja Multi-Config 等）可能把
# compile_commands.json 写进配置子目录；这些是 CMake 的标准配置名。
_CMAKE_MULTI_CONFIG_NAMES = ("Debug", "Release", "RelWithDebInfo", "MinSizeRel")


def test_project_config(cfg):
    """返回测试工程的编译数据库生成配置。

    测试工程复用主工程的大部分工具配置，但源码根、构建目录、构建系统和
    configure/build 参数来自 ``[test_project]``（公共解析后的规范化字段）。
    ``root`` 取入口文件所在目录：CMake 的 ``-S`` 与 qmake 的工程文件查找都
    以它为准；``configure_args`` 在两种构建系统下语义一致，没有 qmake
    专用的 ``qmake_args``。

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
        child["cmake_args"] = []
        child["qmake_args"] = list(test["configure_args"])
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


def find_test_project_database(child):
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
    found = find_test_project_database(child)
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


def generate_cmake_test_project(child):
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
    result = run_command(command, child["build_dir"])
    if result.returncode != 0:
        print("[cxx-standardize] test_project cmake configure failed")
        _print_stderr(result)
        return None
    directory = find_test_project_database(child)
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


def generate_test_project_compile_commands(child):
    """按测试工程声明的构建系统生成编译数据库。

    Args:
        child (dict): 测试工程配置视图。

    Returns:
        str | None: 数据库目录；失败时为 None。
    """
    if child["build_system"] == "cmake":
        return generate_cmake_test_project(child)
    return generate_qmake(child)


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
    result = run_command(command, child["build_dir"])
    if result.returncode != 0:
        print("[cxx-standardize] test_project build failed")
        _print_stderr(result)
        return False
    return True


def build_test_project(child):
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
    result = run_command(command, child["build_dir"])
    if result.returncode != 0:
        print("[cxx-standardize] test_project build failed")
        _print_stderr(result)
        return False
    return True


def merge_compile_commands(cfg, main_dir, test_dir):
    """把主工程与测试工程的编译数据库合并到独立目录。

    两个数据库的 ``directory`` 字段保持原值，clang-tidy 按条目自己的
    工作目录解析命令；合并只负责让同一个 ``-p`` 能查到两类文件。去重按
    "条目目录 + file" 解析后的绝对路径进行，相对 ``file`` 不会因进程 cwd
    相同而被误判为同一个文件。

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
            # file 可能是相对路径：compile_commands 规范要求它相对条目自己的
            # directory 解析，而不是相对本进程的当前目录。按 cwd 解析会让两个
            # 工程里同名的相对文件（例如都用 main.cpp）算出同一个 key，合并时
            # 静默丢掉其中一条，clang-tidy 随后对缺条目的文件报错误诊断。
            base = entry_directory(entry, database_path(directory))
            source = (file_path if os.path.isabs(file_path)
                      else os.path.join(str(base), file_path))
            key = path_key(source)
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
